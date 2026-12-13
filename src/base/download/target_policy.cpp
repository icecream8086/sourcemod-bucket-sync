#include "bucket_sync/download/target_policy.h"

#include <algorithm>
#include <cctype>
#include <string>
#include <utility>
#include <variant>

namespace bucket_sync
{

std::string ArchiveStem(std::string_view archive_name)
{
    std::string name =
        std::filesystem::path(std::string(archive_name)).filename().string();
    std::string lower(name);
    std::transform(lower.begin(), lower.end(), lower.begin(),
                   [](unsigned char c) {
                       return static_cast<char>(std::tolower(c));
                   });
    static constexpr std::string_view suffixes[] = {
        ".tar.zst", ".tar.gz", ".zst", ".gz", ".tgz"};
    for (const std::string_view suffix : suffixes)
    {
        if (lower.size() > suffix.size() &&
            lower.compare(lower.size() - suffix.size(), suffix.size(),
                          suffix) == 0)
        {
            name.resize(name.size() - suffix.size());
            break;
        }
    }
    if (name.empty() || name == "." || name == "..")
        name = "archive";
    return name;
}

std::filesystem::path TargetPolicy::normalize(std::filesystem::path path)
{
    path = path.lexically_normal();
    while (!path.empty() && path.filename().empty() &&
           path != path.root_path())
        path = path.parent_path();
    return path;
}

std::filesystem::path TargetPolicy::staging_for(
    const std::filesystem::path &target)
{
    const std::filesystem::path normalized = normalize(target);
    const std::string name = normalized.filename().string();
    if (name.empty())
        return {};
    return normalized.parent_path() / (name + ".extract.tmp");
}

std::filesystem::path TargetPolicy::merge_for(
    const std::filesystem::path &target)
{
    const std::filesystem::path normalized = normalize(target);
    const std::string name = normalized.filename().string();
    if (name.empty())
        return {};
    return normalized.parent_path() / (name + ".merge.tmp");
}

TargetPolicy::TargetPolicy(const SyncConfig &config)
    : root_(config.options.root),
      extract_into_subdir_(config.options.archive.into_subdir)
{
}

std::string TargetPolicy::archive_name(const SyncEntry &entry) const
{
    if (const auto *key = std::get_if<ObjectKey>(&entry.source))
        return std::filesystem::path(key->value).filename().string();
    if (const auto *url = std::get_if<RemoteUrl>(&entry.source))
        return std::filesystem::path(url->value).filename().string();
    return {};
}

std::string TargetPolicy::archive_stem(const SyncEntry &entry) const
{
    return ArchiveStem(archive_name(entry));
}

std::filesystem::path TargetPolicy::target(const SyncEntry &entry) const
{
    std::filesystem::path path = normalize(root_ / entry.destination.path);
    if (entry.extract == ExtractMode::None || !extract_into_subdir_)
        return path;
    path /= archive_stem(entry);
    return normalize(std::move(path));
}

std::filesystem::path TargetPolicy::staging(const SyncEntry &entry) const
{
    return staging_for(target(entry));
}

std::filesystem::path TargetPolicy::merge(const SyncEntry &entry) const
{
    return merge_for(target(entry));
}

std::string TargetPolicy::state_key(const std::filesystem::path &target) const
{
    const std::filesystem::path relative = target.lexically_relative(root_);
    if (!relative.empty() && relative.begin()->string() != "..")
        return relative.lexically_normal().string();
    return target.lexically_normal().string();
}

bool TargetPolicy::dedicated_archive(const SyncEntry &entry) const
{
    if (entry.extract == ExtractMode::None)
        return false;
    if (extract_into_subdir_)
        return true;
    return target(entry).filename() ==
           std::filesystem::path(archive_stem(entry));
}

} // namespace bucket_sync
