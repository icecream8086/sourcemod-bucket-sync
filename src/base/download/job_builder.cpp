#include "bucket_sync/download/job_builder.h"

#include "retry.h"
#include "bucket_sync/sha256.h"

#include <algorithm>
#include <chrono>
#include <filesystem>
#include <map>
#include <set>
#include <string>
#include <utility>

namespace bucket_sync
{
namespace
{

std::string PathString(const std::filesystem::path &path)
{
    return path.string();
}

bool IsUnderRoot(const std::filesystem::path &root,
                 const std::filesystem::path &path)
{
    const std::string root_norm = root.lexically_normal().string();
    const std::string path_norm = path.lexically_normal().string();
    if (root_norm.empty() || path_norm == root_norm)
        return path_norm == root_norm;
    if (root_norm.back() == '/')
        return path_norm.rfind(root_norm, 0) == 0;
    return path_norm.size() > root_norm.size() &&
           path_norm.compare(0, root_norm.size(), root_norm) == 0 &&
           path_norm[root_norm.size()] == '/';
}

} // namespace

JobBuilder::JobBuilder(Context context) : context_(std::move(context))
{
}

void JobBuilder::Log(std::string_view message) const
{
    if (context_.log)
        context_.log(message);
}
bool JobBuilder::ArchiveTreeCurrent(const SyncEntry &entry,
                                           std::string_view state_key,
                                           std::uint64_t source_size,
                                           std::string_view identity) const
{
    if (!context_.state.HasPath() || identity.empty())
        return false;
    const std::filesystem::path target =
        context_.targets.target(entry).Path();
    const StateStore::ArchiveEntry *record = context_.state.FindArchive(
        std::string(context_.targets.state_key(target).View()),
        std::string(state_key));
    if (record == nullptr || record->key != state_key ||
        record->size != source_size || record->identity != identity)
        return false;

    std::error_code ec;
    if (!std::filesystem::is_directory(target, ec))
        return false;
    for (const auto &[relative, file] : record->files)
    {
        const std::filesystem::path path = target / relative;
        if (!std::filesystem::is_regular_file(path, ec))
            return false;
        if (static_cast<std::uint64_t>(std::filesystem::file_size(path, ec)) !=
            file.size)
            return false;
        std::string hash_error;
        const std::string hash = Sha256::FileHex(PathString(path), hash_error);
        if (!hash_error.empty() || hash != file.sha256)
            return false;
    }
    return true;
}

Result<void> JobBuilder::Build(std::vector<DownloadJob> &items)
{
    std::string error;
    if (!BuildImpl(items, error))
        return Fail(error.empty() ? "cannot plan downloads" : error);
    return {};
}

bool JobBuilder::BuildImpl(std::vector<DownloadJob> &items, std::string &error)
{
    const SyncOptions &options = context_.config.options;
    std::vector<DownloadJob> built;
    std::set<std::string> source_keys;
    std::map<std::string, bool> target_is_archive;
    std::set<std::string> target_state_keys;
    auto allow_target = [&](const std::filesystem::path &target,
                            bool archive, std::string_view label) {
        const std::string normalized = target.lexically_normal().string();
        const auto found = target_is_archive.find(normalized);
        if (found != target_is_archive.end())
        {
            if (!found->second || !archive)
            {
                error = "duplicate target " + normalized + " for " +
                        std::string(label);
                return false;
            }
            return true;
        }
        target_is_archive.emplace(normalized, archive);
        return true;
    };

    for (const SyncEntry &entry : context_.config.files)
    {
        if (!entry.sync)
            continue;
        if (context_.token.IsCancelled())
        {
            error = "cancelled";
            return false;
        }

        if (const std::string *key = ObjectKeyOf(entry.source))
        {
            if (!source_keys.insert(*key).second)
            {
                error = "duplicate source key " + *key;
                return false;
            }
            DownloadJob item;
            item.label = *key;
            item.display_key = SourceName(entry.source);
            item.state_key = *key;
            item.archive_name =
                std::filesystem::path(*key).filename().string();
            item.target = context_.targets.target(entry).Path();
            item.sha256 = entry.sha256;
            item.extract = entry.extract;
            item.source = context_.make_source(*key);
            item.renamed = entry.destination.renamed;

            if (item.extract != ExtractMode::None)
            {
                const Result<std::uint64_t> measured = item.source->Size();
                if (measured &&
                    ArchiveTreeCurrent(entry, item.state_key, *measured,
                                       item.source->Identity()))
                {
                    Log("archive skipped (manifest match) key=" + *key);
                    continue;
                }
            }

            if (!allow_target(item.target, item.extract != ExtractMode::None,
                              item.label))
                return false;
            built.push_back(std::move(item));
            continue;
        }

        const RemoteUrl &url = std::get<RemoteUrl>(entry.source);
        if (context_.resolver == nullptr)
        {
            error = "remote url source needs a resolver: " + url.value;
            return false;
        }
        HttpTransport *http = context_.resolver->Transport();
        if (http == nullptr)
        {
            error = "resolver has no HTTP transport for " + url.value;
            return false;
        }

        FetchPlan plan;
        if (!ResolveWithRetry(url, plan, error))
            return false;
        if (plan.parts.empty())
        {
            error = "remote resolver returned no files for " + url.value;
            return false;
        }
        if (entry.destination.kind == DestinationKind::File &&
            plan.parts.size() != 1)
        {
            error = "remote source expands to " +
                    std::to_string(plan.parts.size()) +
                    " files; dest must end with '/'";
            return false;
        }

        std::set<std::string> plan_targets;
        for (std::size_t i = 0; i < plan.parts.size(); ++i)
        {
            FetchPart &part = plan.parts[i];
            DownloadJob item;
            item.label = part.url;
            item.display_key = SourceName(entry.source);
            // Steam CDN file_url values can be signed and rotate between
            // resolves. Use the resolver's stable identity (workshop/gamemaps
            // id) for state and dedup; the URL is only the transfer address.
            item.state_key = part.identity.empty() ? part.url : part.identity;
            // The config rejects a digest on url entries today; the field
            // stays generic, so a digest would apply to every resolved part.
            item.sha256 = entry.sha256;
            item.extract = entry.extract;
            item.archive_name = part.filename;

            if (entry.destination.kind == DestinationKind::File)
            {
                item.target = options.root / entry.destination.path;
            }
            else
            {
                std::string name = SanitizeRemoteFilename(
                    part.filename, "item-" + std::to_string(i));
                // The sanitizer already guarantees one safe component; reject
                // anything unexpected instead of trusting it blindly.
                if (name.empty() || name == "." || name == ".." ||
                    name.find('/') != std::string::npos ||
                    name.find('\\') != std::string::npos)
                {
                    error = "unsafe remote filename for " + part.url + ": " +
                            name;
                    return false;
                }
                std::filesystem::path candidate =
                    options.root / entry.destination.path / name;
                std::string normalized = candidate.lexically_normal().string();
                // Different raw names can sanitize to one component. Keep the
                // plan's targets unique by suffixing within this plan only.
                std::string stem = name;
                std::string extension;
                const std::size_t dot = name.find_last_of('.');
                if (dot != std::string::npos && dot > 0)
                {
                    stem = name.substr(0, dot);
                    extension = name.substr(dot);
                }
                unsigned suffix = 2;
                while (plan_targets.count(normalized) != 0)
                {
                    name = stem + "-" + std::to_string(suffix++) + extension;
                    candidate =
                        options.root / entry.destination.path / name;
                    normalized = candidate.lexically_normal().string();
                }
                plan_targets.insert(normalized);
                item.target = std::move(candidate);
            }

            if (!IsUnderRoot(options.root, item.target))
            {
                error = "remote destination escapes the sync root: " +
                        item.target.lexically_normal().string();
                return false;
            }
            const std::string normalized =
                item.target.lexically_normal().string();
            if (!target_state_keys
                     .insert(normalized + '\n' + item.state_key)
                     .second)
            {
                Log("duplicate remote part skipped key=" + item.state_key);
                continue;
            }
            if (!allow_target(item.target, item.extract != ExtractMode::None,
                              item.label))
                return false;

            item.source = std::make_unique<HttpByteSource>(*http, std::move(part));
            built.push_back(std::move(item));
        }
    }
    items = std::move(built);
    return true;
}

bool JobBuilder::ResolveWithRetry(const RemoteUrl &url, FetchPlan &plan,
                                         std::string &error)
{
    const SyncOptions &options = context_.config.options;
    const unsigned attempts = options.download.retries + 1;
    const auto retry_deadline = context_.clock.Now() +
                                std::chrono::seconds(options.download.retry_budget_seconds);
    unsigned attempt = 0;
    std::string last_error;
    while (true)
    {
        if (context_.token.IsCancelled())
        {
            error = "cancelled";
            return false;
        }
        if (!context_.unlimited_retry)
        {
            if (attempt >= attempts)
                break;
            if (options.download.retry_budget_seconds > 0 &&
                context_.clock.Now() >= retry_deadline)
                break;
        }

        const auto started = context_.clock.Now();
        Result<FetchPlan> resolved = context_.resolver->Resolve(url, context_.token);
        const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
            context_.clock.Now() - started);
        if (resolved)
        {
            plan = std::move(*resolved);
            return true;
        }
        const Error &failure = resolved.error();
        const std::string resolve_error = failure.message;
        last_error = resolve_error;
        // A 404/permission failure never becomes good by retrying, even in a
        // forced run.
        if (IsUnrecoverableError(failure))
        {
            error = resolve_error;
            return false;
        }

        const std::string attempt_label =
            context_.unlimited_retry ? "/unbounded" : "/" + std::to_string(attempts);
        Log("resolve retry url=" + url.value + " attempt=" +
            std::to_string(attempt + 1) + attempt_label +
            " ms=" + std::to_string(elapsed.count()) + " err=" + resolve_error);

        const unsigned exponent = std::min<unsigned>(attempt, 20);
        std::uint64_t backoff = std::min<std::uint64_t>(
            options.download.retry_backoff_max_ms,
            static_cast<std::uint64_t>(options.download.retry_backoff_ms) *
                (std::uint64_t{1} << exponent));
        if (backoff == 0)
            backoff = 1;
        if (!context_.unlimited_retry && options.download.retry_budget_seconds > 0 &&
            context_.clock.Now() +
                    std::chrono::milliseconds(backoff) >=
                retry_deadline)
            break;
        SleepUnlessCancelled(context_.token, backoff, context_.clock);
        ++attempt;
    }
    if (last_error.empty())
        error = "resolve failed";
    else
        error = std::move(last_error);
    return false;
}

} // namespace bucket_sync
