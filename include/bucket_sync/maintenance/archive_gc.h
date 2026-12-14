#pragma once

#include "bucket_sync/config.h"
#include "bucket_sync/state_store.h"

#include <cstdint>
#include <filesystem>
#include <functional>
#include <set>
#include <string>
#include <string_view>
#include <vector>

namespace bucket_sync
{
class ArchiveManifestStore;
}

namespace bucket_sync::maintenance_internal
{

struct OrphanArchive
{
    std::filesystem::path target;
    std::string key;
    std::uint64_t size = 0;
    std::string identity;
    std::string state_dest;
    bool has_state = false;
    bool has_manifest = false;
};

struct OrphanArchivePlan
{
    std::vector<OrphanArchive> orphans;
};

// Read-only discovery of orphan archive records.
[[nodiscard]] bool PlanOrphanArchives(
    const SyncConfig &config, const StateStore &state,
    const ArchiveManifestStore &manifests,
    const std::set<std::string> &configured_archive_keys,
    OrphanArchivePlan &plan, std::string &error);

// Apply a previously computed plan. Cache/identity errors retain the index.
[[nodiscard]] std::size_t ExecuteOrphanArchivePlan(
    const SyncConfig &config, StateStore &state,
    ArchiveManifestStore &manifests, const OrphanArchivePlan &plan,
    const std::set<std::filesystem::path> &configured_targets,
    const std::function<bool(std::string_view)> &still_configured,
    bool &state_changed, std::string &error);

// Convenience composition used by clean.
[[nodiscard]] std::size_t ReclaimOrphanArchives(
    const SyncConfig &config, StateStore &state,
    ArchiveManifestStore &manifests,
    const std::set<std::string> &configured_archive_keys,
    const std::set<std::filesystem::path> &configured_targets,
    const std::function<bool(std::string_view)> &still_configured,
    bool &state_changed, std::string &error);

} // namespace bucket_sync::maintenance_internal
