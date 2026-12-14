#include "bucket_sync/downloader.h"
#include "bucket_sync/download/archive_downloader.h"
#include "bucket_sync/download/archive_sink.h"
#include "bucket_sync/download/file_downloader.h"
#include "bucket_sync/download/file_sink.h"
#include "bucket_sync/download/job_builder.h"
#include "bucket_sync/download/publisher.h"
#include "bucket_sync/download/resume_store.h"
#include "bucket_sync/download/retry.h"
#include "bucket_sync/download/sequential.h"
#include "bucket_sync/unique_fd.h"
#ifdef BUCKET_ARCHIVE_ENABLED
#include "bucket_sync/archive.h"
#endif
#include "bucket_sync/vpk.h"
#include "bucket_sync/memory.h"

#include "bucket_sync/sha256.h"

#include <array>
#include <cerrno>
#include <cctype>
#include <cstring>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <filesystem>
#include <fstream>
#include <limits>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <set>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

namespace bucket_sync
{
namespace
{

std::string PathString(const std::filesystem::path &path)
{
    return path.string();
}

// Forced runs retry retryable errors indefinitely. Backend errors are plain
// strings (OpenDAL/curl), so classify the obvious permanent failures by text;
// anything else keeps retrying. This is deliberately conservative: a false
// "retryable" only costs time, a false "unrecoverable" aborts a forced run.
// ByteSource over one object key. Backend errors are plain strings, so they are
// wrapped verbatim: logs and tests rely on the exact "not found" wording.
class BackendByteSource final : public ByteSource
{
public:
    BackendByteSource(StorageBackend &backend, std::string key,
                      ReaderTuning tuning = {})
        : backend_(backend), key_(std::move(key)), tuning_(tuning)
    {
    }

    [[nodiscard]] std::string_view Name() const override { return key_; }

    [[nodiscard]] std::string Identity() const override { return identity_; }

    [[nodiscard]] Result<std::uint64_t> Size() override
    {
        if (size_)
            return *size_;
        ObjectInfo info;
        std::string error;
        if (!backend_.Stat(key_, info, error))
            return Fail(error.empty() ? "stat failed" : error);
        std::string identity;
        if (!info.etag.empty())
            identity = "etag:" + info.etag;
        if (info.last_modified_ms >= 0)
        {
            if (!identity.empty())
                identity += "|";
            identity += "mtime:" + std::to_string(info.last_modified_ms);
        }
        identity_ = std::move(identity);
        size_ = info.size;
        return info.size;
    }

    [[nodiscard]] Result<void> ReadRange(std::uint64_t offset,
                                         std::span<std::byte> out) override
    {
        std::string error;
        if (!backend_.ReadRange(key_, offset, out, error))
            return Fail(error.empty() ? "range read failed" : error);
        return {};
    }

    [[nodiscard]] std::unique_ptr<ByteStream>
    OpenStream(std::string *error) override
    {
        std::string backend_error;
        std::unique_ptr<ByteStream> stream =
            backend_.OpenReader(key_, tuning_, backend_error);
        if (!stream && error != nullptr)
            *error = backend_error;
        return stream;
    }

private:
    StorageBackend &backend_;
    std::string key_;
    ReaderTuning tuning_;
    std::string identity_;
    std::optional<std::uint64_t> size_;
};

// Resume sidecars that the chunked pipeline may leave next to a target.
std::array<std::filesystem::path, 4>
PartialSidecars(const std::filesystem::path &target)
{
    const std::filesystem::path part =
        std::filesystem::path(target.string() + ".part");
    return {part, std::filesystem::path(part.string() + ".bitmap"),
            std::filesystem::path(part.string() + ".sha256"),
            std::filesystem::path(part.string() + ".durable")};
}

// Remote parts are recorded with their stable resolver identity (Steam
// publishedfileid / gamemaps id); older state records used the resolved URL.
bool IsRemotePartKey(std::string_view key)
{
    return key.rfind("http://", 0) == 0 || key.rfind("https://", 0) == 0 ||
           key.rfind("steam:", 0) == 0 || key.rfind("gamemaps:", 0) == 0;
}

// Removes one file; returns 1 when something was removed. A missing file is
// fine, a real error is reported through `error`.
std::size_t RemoveSidecar(const std::filesystem::path &path, std::string &error)
{
    std::error_code ec;
    if (std::filesystem::remove(path, ec))
        return 1;
    if (ec)
        error = "cannot remove " + path.string() + ": " + ec.message();
    return 0;
}

// Removes an extraction staging directory plus its `<staging>.part` archive
// temp file; returns the number of removed entries.
std::size_t RemoveExtractionStaging(const std::filesystem::path &staging,
                                    std::string &error)
{
    if (staging.empty())
        return 0;
    std::error_code ec;
    std::size_t removed =
        static_cast<std::size_t>(std::filesystem::remove_all(staging, ec));
    std::string message;
    if (ec)
        message = "cannot remove " + PathString(staging) + ": " + ec.message();
    std::string sidecar_error;
    removed += RemoveSidecar(std::filesystem::path(staging.string() + ".part"),
                             sidecar_error);
    removed += RemoveSidecar(
        std::filesystem::path(staging.string() + ".part.meta"), sidecar_error);
    if (message.empty())
        message = std::move(sidecar_error);
    error = std::move(message);
    return removed;
}

// Lexical containment check (no filesystem access): true when `path` is
// `root` itself or lies below it. An empty/"." root accepts everything.
bool IsUnderRoot(const std::filesystem::path &root,
                 const std::filesystem::path &path)
{
    const std::string root_norm = root.lexically_normal().string();
    if (root_norm.empty() || root_norm == ".")
        return true;
    const std::string path_norm = path.lexically_normal().string();
    if (path_norm == root_norm || root_norm == "/")
        return path_norm == root_norm || path_norm.rfind(root_norm, 0) == 0;
    return path_norm.size() > root_norm.size() &&
           path_norm.compare(0, root_norm.size(), root_norm) == 0 &&
           path_norm[root_norm.size()] == '/';
}



// Sleep in small slices so a cancel/stop request is observed quickly even
// when the configured retry backoff is tens of seconds.
} // namespace

std::size_t CleanupPartialFiles(const SyncConfig &config, std::string &error)
{
    std::string cleanup_error;
    std::size_t removed = 0;
    const std::filesystem::path &root = config.options.root;
    TargetPolicy targets(config);

    // Remote collection parts are committed independently, so the entries
    // alone cannot name their sidecars. The state manifest records every part
    // with its URL as identity; use those destinations to find the leftovers.
    StateStore state(config.options.state_path);
    std::vector<std::string> remote_targets;
    if (state.HasPath())
    {
        std::string state_cleanup_error;
        if (state.Load(state_cleanup_error))
        {
            for (const auto &[dest, record] : state.Entries())
            {
                if (IsRemotePartKey(record.key))
                    remote_targets.push_back(dest);
            }
        }
        else
        {
            cleanup_error = "cannot read state manifest: " + state_cleanup_error;
        }
    }

    for (const SyncEntry &entry : config.files)
    {
        const std::filesystem::path target = targets.target(entry);
        if (entry.destination.kind == DestinationKind::File)
        {
            // File destinations own the sidecars next to the target file.
            for (const auto &path : PartialSidecars(target))
                removed += RemoveSidecar(path, cleanup_error);
            continue;
        }

        // Directory destinations own their extraction staging directory; the
        // files inside the destination are never touched by clean.
        removed += RemoveExtractionStaging(TargetPolicy::staging_for(target), cleanup_error);
        removed += RemoveExtractionStaging(TargetPolicy::merge_for(target), cleanup_error);
        removed += RemoveExtractionStaging(
            std::filesystem::path(target.string() + ".group.tmp"), cleanup_error);
    }

    // Only clean sidecars that belong to a configured directory destination;
    // a stale manifest must not reach outside the sync map.
    std::vector<std::filesystem::path> collections;
    for (const SyncEntry &entry : config.files)
    {
        if (entry.destination.kind == DestinationKind::Directory)
            collections.push_back(root / entry.destination.path);
    }
    for (const std::string &dest : remote_targets)
    {
        const std::filesystem::path target = root / std::filesystem::path(dest);
        const bool in_collection =
            std::any_of(collections.begin(), collections.end(),
                        [&](const std::filesystem::path &dir) {
                            return IsUnderRoot(dir, target);
                        });
        if (!in_collection)
            continue;
        for (const auto &path : PartialSidecars(target))
            removed += RemoveSidecar(path, cleanup_error);
    }
    if (!cleanup_error.empty())
        error = std::move(cleanup_error);
    return removed;
}

// Removes directories below target that became empty. The target itself is
// only removed if it is empty too; unrelated files keep their parents.
void RemoveEmptyDirs(const std::filesystem::path &target)
{
    std::error_code ec;
    if (!std::filesystem::is_directory(target, ec))
        return;
    std::vector<std::filesystem::path> dirs;
    std::filesystem::recursive_directory_iterator it(
        target, std::filesystem::directory_options::skip_permission_denied, ec);
    const std::filesystem::recursive_directory_iterator end;
    for (; it != end; it.increment(ec))
    {
        if (ec)
            return;
        if (it->is_directory(ec))
            dirs.push_back(it->path());
    }
    std::sort(dirs.begin(), dirs.end(),
              [](const std::filesystem::path &a,
                 const std::filesystem::path &b) {
                  return a.string().size() > b.string().size();
              });
    for (const auto &dir : dirs)
    {
        ec.clear();
        std::filesystem::remove(dir, ec);
    }
    ec.clear();
    std::filesystem::remove(target, ec);
}

std::size_t PruneDownloadedFiles(const SyncConfig &config, std::string &error)
{
    std::string prune_error;
    std::size_t removed = 0;
    const std::filesystem::path &root = config.options.root;
    TargetPolicy targets(config);

    StateStore state(config.options.state_path);
    bool state_loaded = false;
    bool state_changed = false;
    if (state.HasPath())
    {
        std::string state_prune_error;
        if (state.Load(state_prune_error))
            state_loaded = true;
        else
            prune_error = "cannot read state manifest: " + state_prune_error;
    }

    for (const SyncEntry &entry : config.files)
    {
        const std::filesystem::path target = targets.target(entry);
        if (entry.destination.kind == DestinationKind::File)
        {
            std::error_code ec;
            if (std::filesystem::remove(target, ec))
                ++removed;
            else if (ec)
                prune_error = "cannot remove " + target.string() + ": " + ec.message();
            continue;
        }

        if (entry.extract != ExtractMode::None)
        {
            const std::filesystem::path relative =
                target.lexically_relative(root);
            const std::string dest_key =
                (!relative.empty() && relative.begin()->string() != "..")
                    ? relative.lexically_normal().string()
                    : target.lexically_normal().string();

            const StateStore::ArchiveEntries *records =
                state_loaded ? state.FindArchives(dest_key) : nullptr;
            const bool dedicated = targets.dedicated_archive(entry);

            if (records != nullptr && !records->empty())
            {
                // Remove only files owned by this entry's key. A remote
                // collection may own several part keys under one target, so a
                // non-object entry removes all of them.
                std::vector<std::string> keys;
                if (const auto *object =
                        std::get_if<ObjectKey>(&entry.source))
                {
                    keys.push_back(object->value);
                }
                else
                {
                    for (const auto &[key, record] : *records)
                        keys.push_back(key);
                }

                bool failed = false;
                bool any_managed = false;
                for (const std::string &key : keys)
                {
                    const auto found = records->find(key);
                    if (found == records->end() || !found->second.managed_files)
                        continue;
                    any_managed = true;
                    for (const auto &[name, file] : found->second.files)
                    {
                        const std::filesystem::path path = target / name;
                        if (!IsUnderRoot(target, path))
                        {
                            prune_error = "refusing archive prune path outside target: " +
                                    path.string();
                            failed = true;
                            continue;
                        }
                        std::error_code ec;
                        if (std::filesystem::is_regular_file(path, ec))
                        {
                            if (std::filesystem::remove(path, ec))
                                ++removed;
                            else if (ec)
                            {
                                prune_error = "cannot remove " + path.string() + ": " +
                                        ec.message();
                                failed = true;
                            }
                        }
                        else if (ec)
                        {
                            prune_error = "cannot inspect " + path.string() + ": " +
                                    ec.message();
                            failed = true;
                        }
                    }
                }
                RemoveEmptyDirs(target);
                if (any_managed && !failed)
                {
                    if (const auto *object =
                            std::get_if<ObjectKey>(&entry.source))
                    {
                        state.EraseArchive(dest_key, object->value);
                    }
                    else
                    {
                        state.EraseArchives(dest_key);
                    }
                    state_changed = true;
                }
                if (any_managed)
                    continue;
            }

            if (!dedicated)
            {
                prune_error = "refusing to prune shared archive dest " +
                        target.string() +
                        " without a managed manifest; use extract_into_subdir "
                        "or a dedicated dest";
                continue;
            }

            std::error_code ec;
            removed += std::filesystem::remove_all(target, ec);
            if (ec)
            {
                prune_error = "cannot remove " + target.string() + ": " + ec.message();
            }
            else if (state_loaded)
            {
                state.EraseArchives(dest_key);
                state_changed = true;
            }
            continue;
        }

        // Remote collection: the directory may be shared with other addons, so
        // only files recorded in the manifest are ours to delete. Without a
        // manifest there is no proof of ownership and nothing is removed.
        if (!state_loaded)
            continue;
        std::vector<std::string> owned;
        for (const auto &[dest, record] : state.Entries())
        {
            if (!IsRemotePartKey(record.key))
                continue;
            const std::filesystem::path path = root / std::filesystem::path(dest);
            if (!IsUnderRoot(target, path))
                continue;
            std::error_code ec;
            bool removed_ok = true;
            if (std::filesystem::is_regular_file(path, ec))
            {
                if (std::filesystem::remove(path, ec))
                    ++removed;
                else if (ec)
                {
                    prune_error = "cannot remove " + path.string() + ": " +
                            ec.message();
                    removed_ok = false;
                }
            }
            // Keep the manifest record if the file could not be removed, so a
            // later prune can retry instead of orphaning it.
            if (removed_ok)
                owned.push_back(dest);
        }
        for (const std::string &dest : owned)
        {
            state.Erase(dest);
            state_changed = true;
        }
    }

    if (state_changed)
    {
        std::string state_prune_error;
        if (!state.Save(state_prune_error))
            prune_error = "cannot save state manifest: " + state_prune_error;
    }
    if (!prune_error.empty())
        error = std::move(prune_error);
    return removed;
}

ChunkedDownloader::ChunkedDownloader(StorageBackend &backend, const SyncConfig &config,
                                     ProgressTracker &progress,
                                     const CancellationToken &token, LogFn logger,
                                     bool unlimited_retry,
                                     RemoteResolver *resolver)
    : backend_(backend), config_(config), targets_(config),
      state_(config.options.state_path),
      progress_(progress), token_(token), logger_(std::move(logger)),
      unlimited_retry_(unlimited_retry), resolver_(resolver)
{
}

void ChunkedDownloader::Log(std::string_view message) const
{
    if (!logger_)
        return;
    std::lock_guard lock(log_mutex_);
    logger_(message);
}

std::string
ChunkedDownloader::StateKeyFor(const std::filesystem::path &target) const
{
    return targets_.state_key(target);
}

namespace
{

} // namespace

Result<void> ChunkedDownloader::Run()
{
    std::string error;
    if (token_.IsCancelled())
    {
        progress_.SetState(SyncState::Cancelling);
        return Fail("cancelled");
    }
    if (state_.HasPath())
    {
        std::string state_error;
        if (!state_.Load(state_error))
            Log("state manifest ignored: " + state_error);
    }

    // Plan everything (resolve remote entries, validate targets) before
    // progress.Begin so a planning failure cannot leave the UI showing a
    // partial run.
    std::vector<DownloadJob> items;
    if (!BuildDownloadJobs(items, error))
    {
        if (token_.IsCancelled())
        {
            progress_.SetState(SyncState::Cancelling);
            return Fail("cancelled");
        }
        return Fail(error.empty() ? "cannot plan downloads" : error);
    }
    if (token_.IsCancelled())
    {
        progress_.SetState(SyncState::Cancelling);
        return Fail("cancelled");
    }

    std::uint64_t total_bytes = 0;
    for (DownloadJob &item : items)
    {
        if (token_.IsCancelled())
        {
            progress_.SetState(SyncState::Cancelling);
            return Fail("cancelled");
        }
        std::uint64_t size = 0;
        if (!SizeWithRetry(*item.source, size, error))
        {
            if (token_.IsCancelled())
            {
                progress_.SetState(SyncState::Cancelling);
                return Fail("cancelled");
            }
            return Fail(error.empty() ? "stat failed" : error);
        }
        total_bytes += size;
    }

    const std::uint64_t enabled_files = items.size();
    progress_.Begin(total_bytes, enabled_files);
    Log("run mem before " + FormatMemory(ReadMemoryStats()));
    Log("run start files=" + std::to_string(enabled_files) +
        " bytes=" + std::to_string(total_bytes) +
        " chunk=" + std::to_string(config_.options.download.chunk_size) +
        " threads=" + std::to_string(config_.options.download.threads));

    std::vector<GroupMember> files;
    std::vector<std::pair<std::filesystem::path, std::vector<GroupMember>>>
        groups;
    {
        std::map<std::string, std::size_t> group_index;
        for (std::size_t index = 0; index < items.size(); ++index)
        {
            const DownloadJob &item = items[index];
            if (item.extract == ExtractMode::None)
            {
                files.push_back(GroupMember{&item,
                                            static_cast<std::uint64_t>(index)});
                continue;
            }
            const std::filesystem::path normalized =
                item.target.lexically_normal();
            const std::string key = normalized.string();
            auto found = group_index.find(key);
            if (found == group_index.end())
            {
                group_index.emplace(key, groups.size());
                groups.push_back({normalized, {}});
                found = group_index.find(key);
            }
            groups[found->second].second.push_back(
                GroupMember{&item, static_cast<std::uint64_t>(index)});
        }
    }

    for (const auto &group : groups)
    {
        if (token_.IsCancelled())
        {
            progress_.SetState(SyncState::Cancelling);
            return Fail("cancelled");
        }
        if (!DownloadArchiveGroup(group.first, group.second, error))
        {
            TrimAllocator();
            Log("run mem after failure " + FormatMemory(ReadMemoryStats()));
            return Fail(error.empty() ? "download failed" : error);
        }
        TrimAllocator();
        Log("run mem after group " + FormatMemory(ReadMemoryStats()));
    }

    for (const GroupMember &member : files)
    {
        if (token_.IsCancelled())
        {
            progress_.SetState(SyncState::Cancelling);
            return Fail("cancelled");
        }
        if (!DownloadWork(*member.job, member.index, error))
        {
            TrimAllocator();
            Log("run mem after failure " + FormatMemory(ReadMemoryStats()));
            return Fail(error.empty() ? "download failed" : error);
        }
        TrimAllocator();
        Log("run mem after file " + FormatMemory(ReadMemoryStats()));
    }

    TrimAllocator();
    Log("run mem after " + FormatMemory(ReadMemoryStats()));
    progress_.SetState(SyncState::Completed);
    return {};
}

bool ChunkedDownloader::BuildDownloadJobs(std::vector<DownloadJob> &items,
                                          std::string &error)
{
    JobBuilder::Context context{
        .config = config_,
        .targets = targets_,
        .state = state_,
        .token = token_,
        .make_source =
            [this](const std::string &key) -> std::unique_ptr<ByteSource> {
                return std::make_unique<BackendByteSource>(
                    backend_, key,
                    ReaderTuning{
                        .concurrent = config_.options.download.threads,
                        .chunk = config_.options.download.chunk_size,
                        .prefetch = config_.options.download.buffer_chunks,
                    });
            },
        .resolver = resolver_,
        .log = [this](std::string_view message) { Log(message); },
        .unlimited_retry = unlimited_retry_,
    };
    JobBuilder builder(std::move(context));
    return builder.Build(items, error);
}

bool ChunkedDownloader::SizeWithRetry(ByteSource &source, std::uint64_t &size,
                                      std::string &error)
{
    const SyncOptions &options = config_.options;
    unsigned attempt = 0;
    while (true)
    {
        if (token_.IsCancelled())
        {
            error = "cancelled";
            return false;
        }

        const auto started = std::chrono::steady_clock::now();
        Result<std::uint64_t> measured = source.Size();
        const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - started);
        if (measured)
        {
            size = *measured;
            return true;
        }
        std::string message = measured.error().message;
        // Same policy as the old Stat loop: normal runs fail immediately,
        // forced runs retry unless the error is permanent.
        if (!unlimited_retry_ || IsUnrecoverableError(message))
        {
            error = std::move(message);
            return false;
        }

        const unsigned exponent = std::min<unsigned>(attempt, 20);
        std::uint64_t backoff = std::min<std::uint64_t>(
            options.download.retry_backoff_max_ms,
            static_cast<std::uint64_t>(options.download.retry_backoff_ms) *
                (std::uint64_t{1} << exponent));
        if (backoff == 0)
            backoff = 1;
        Log("size retry source=" + std::string(source.Name()) + " attempt=" +
            std::to_string(attempt + 1) + " ms=" + std::to_string(backoff) +
            " err=" + message + " elapsed_ms=" + std::to_string(elapsed.count()));
        SleepUnlessCancelled(token_, backoff);
        ++attempt;
    }
}

bool ChunkedDownloader::DownloadWork(const DownloadJob &item, std::uint64_t index,
                                     std::string &error)
{
    if (item.extract != ExtractMode::None)
    {
#ifdef BUCKET_ARCHIVE_ENABLED
        ArchiveDownloader::Context archive_context{
            .options = config_.options,
            .state = state_,
            .targets = targets_,
            .progress = progress_,
            .token = token_,
            .read_range =
                [this](ByteSource &source, std::uint64_t offset,
                       std::span<std::byte> out, std::string &read_error) {
                    return ReadRangeWithRetry(source, offset, out, read_error);
                },
            .log = [this](std::string_view message) { Log(message); },
            .unlimited_retry = unlimited_retry_,
        };
        ArchiveDownloader downloader(std::move(archive_context));
        return downloader.Run(item, index, error);
#else
        error = "archive extraction requested but the archive stack is not built";
        return false;
#endif
    }

    FileDownloader::Context context{
        .options = config_.options,
        .state = state_,
        .targets = targets_,
        .progress = progress_,
        .token = token_,
        .read_range =
            [this](ByteSource &source, std::uint64_t offset,
                   std::span<std::byte> out, std::string &read_error) {
                return ReadRangeWithRetry(source, offset, out, read_error);
            },
        .log = [this](std::string_view message) { Log(message); },
        .unlimited_retry = unlimited_retry_,
    };
    FileDownloader downloader(std::move(context));
    return downloader.Run(item, index, error);
}
bool ChunkedDownloader::DownloadArchiveGroup(
    const std::filesystem::path &target,
    const std::vector<GroupMember> &members, std::string &error)
{
#ifdef BUCKET_ARCHIVE_ENABLED
    // A single archive keeps the established staging path (after-mode resume
    // and sidecar cleanup are observable API), and is already one transaction.
    if (members.size() == 1)
        return DownloadWork(*members.front().job, members.front().index, error);

    const std::filesystem::path group_root =
        std::filesystem::path(target.string() + ".group.tmp");
    std::error_code ec;
    std::filesystem::remove_all(group_root, ec);
    std::filesystem::create_directories(group_root, ec);
    if (ec)
    {
        error = "cannot create group staging " + group_root.string() + ": " +
                ec.message();
        return false;
    }
    auto cleanup = [&]() {
        std::error_code ignored;
        std::filesystem::remove_all(group_root, ignored);
    };

    ArchiveDownloader::Context archive_context{
        .options = config_.options,
        .state = state_,
        .targets = targets_,
        .progress = progress_,
        .token = token_,
        .read_range =
            [this](ByteSource &source, std::uint64_t offset,
                   std::span<std::byte> out, std::string &read_error) {
                return ReadRangeWithRetry(source, offset, out, read_error);
            },
        .log = [this](std::string_view message) { Log(message); },
        .unlimited_retry = unlimited_retry_,
    };

    std::vector<ArchiveDownloader::StagedArchive> staged;
    std::vector<std::filesystem::path> overlays;
    staged.reserve(members.size());
    overlays.reserve(members.size());
    for (const GroupMember &member : members)
    {
        if (token_.IsCancelled())
        {
            cleanup();
            error = "cancelled";
            return false;
        }
        const std::filesystem::path staging =
            group_root / std::to_string(member.index);
        ArchiveDownloader downloader(archive_context);
        ArchiveDownloader::StagedArchive result;
        if (!downloader.RunStaged(*member.job, member.index, staging, result,
                                  error))
        {
            cleanup();
            return false;
        }
        overlays.push_back(result.staging);
        staged.push_back(std::move(result));
        // Staged archives count as completed download units; the whole group
        // is still published as one transaction afterwards.
        progress_.FileFinished();
    }

    if (!PublishMergedTree(target, overlays, error))
    {
        cleanup();
        return false;
    }

    if (state_.HasPath())
    {
        for (const auto &item : staged)
        {
            if (!item.manifest_ready)
            {
                Log("archive manifest skipped for key=" + item.state_key);
                continue;
            }
            StateStore::ArchiveEntry record;
            record.key = item.state_key;
            record.size = item.size;
            record.identity = item.identity;
            record.files = item.files;
            record.managed_files = true;
            state_.UpdateArchive(targets_.state_key(target), item.state_key,
                                 std::move(record));
        }
        std::string save_error;
        if (!state_.Save(save_error))
            Log("archive group state save failed: " + save_error);
    }

    cleanup();
    Log("archive group done target=" + target.string() + " keys=" +
        std::to_string(staged.size()));
    return true;
#else
    (void)target;
    (void)members;
    error = "archive extraction requested but the archive stack is not built";
    return false;
#endif
}

bool ChunkedDownloader::ReadRangeWithRetry(ByteSource &source,
                                           std::uint64_t offset,
                                           std::span<std::byte> out,
                                           std::string &error)
{
    const SyncOptions &options = config_.options;
    const unsigned attempts = options.download.retries + 1;
    const auto retry_deadline = std::chrono::steady_clock::now() +
                                std::chrono::seconds(options.download.retry_budget_seconds);
    unsigned attempt = 0;
    std::string last_error;
    while (true)
    {
        if (token_.IsCancelled())
        {
            error = "cancelled";
            return false;
        }
        if (!unlimited_retry_)
        {
            if (attempt >= attempts)
                break;
            if (options.download.retry_budget_seconds > 0 &&
                std::chrono::steady_clock::now() >= retry_deadline)
                break;
        }

        const Result<void> read = source.ReadRange(offset, out);
        if (read)
            return true;
        const std::string read_error = read.error().message;
        last_error = read_error;
        if (IsUnrecoverableError(read_error))
        {
            error = read_error;
            return false;
        }

        std::string attempt_label;
        if (unlimited_retry_)
        {
            attempt_label = "/unbounded";
        }
        else
        {
            attempt_label = "/";
            attempt_label += std::to_string(attempts);
        }
        std::string message = "range error source=";
        message += source.Name();
        message += " off=";
        message += std::to_string(offset);
        message += " attempt=";
        message += std::to_string(attempt + 1);
        message += attempt_label;
        message += " err=";
        message += read_error;
        Log(message);
        const unsigned exponent = std::min<unsigned>(attempt, 20);
        std::uint64_t backoff = std::min<std::uint64_t>(
            options.download.retry_backoff_max_ms,
            static_cast<std::uint64_t>(options.download.retry_backoff_ms) *
                (std::uint64_t{1} << exponent));
        if (backoff == 0)
            backoff = 1;
        if (!unlimited_retry_ && options.download.retry_budget_seconds > 0 &&
            std::chrono::steady_clock::now() +
                    std::chrono::milliseconds(backoff) >=
                retry_deadline)
            break;
        SleepUnlessCancelled(token_, backoff);
        ++attempt;
    }
    if (last_error.empty())
        error = "range read failed";
    else
        error = std::move(last_error);
    return false;
}



} // namespace bucket_sync
