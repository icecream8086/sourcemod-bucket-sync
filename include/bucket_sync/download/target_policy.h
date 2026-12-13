#pragma once

#include "bucket_sync/config.h"

#include <filesystem>
#include <string>
#include <string_view>

namespace bucket_sync
{

// Single source of truth for download/extraction target paths. Every caller
// that plans, publishes, cleans or prunes must use this type so the same
// archive cannot be seen under two different paths.
class TargetPolicy
{
public:
    explicit TargetPolicy(const SyncConfig &config);

    // Normalized final target: dest, or dest/<archive-stem> when enabled.
    [[nodiscard]] std::filesystem::path target(const SyncEntry &entry) const;

    // Sibling temp directory names derived from the normalized target.
    [[nodiscard]] std::filesystem::path staging(const SyncEntry &entry) const;
    [[nodiscard]] std::filesystem::path merge(const SyncEntry &entry) const;

    // Manifest key relative to the sync root.
    [[nodiscard]] std::string state_key(const std::filesystem::path &target) const;

    // Archive basename and suffix-stripped stem used for the optional subdir.
    [[nodiscard]] std::string archive_name(const SyncEntry &entry) const;
    [[nodiscard]] std::string archive_stem(const SyncEntry &entry) const;

    // True when the archive target is its own dest/<stem> directory (or
    // extract_into_subdir was enabled), so whole-tree prune is safe.
    [[nodiscard]] bool dedicated_archive(const SyncEntry &entry) const;

    [[nodiscard]] static std::filesystem::path normalize(std::filesystem::path path);
    [[nodiscard]] static std::filesystem::path staging_for(
        const std::filesystem::path &target);
    [[nodiscard]] static std::filesystem::path merge_for(
        const std::filesystem::path &target);

private:
    std::filesystem::path root_;
    bool extract_into_subdir_ = false;
};

// Strips .tar.zst/.tar.gz/.zst/.gz/.tgz from a basename.
[[nodiscard]] std::string ArchiveStem(std::string_view archive_name);

} // namespace bucket_sync
