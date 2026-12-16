#include "bucket_sync/maintenance/archive_gc.h"

#include "bucket_sync/archive_manifest.h"
#include "bucket_sync/download/target_policy.h"
#include "bucket_sync/maintenance/fs_ops.h"

#include <filesystem>
#include <fstream>
#include <limits>
#include <map>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace bucket_sync::maintenance_internal
{
namespace
{

using namespace bucket_sync::maintenance_internal;

// Cache metadata written by after-mode archive downloads.
struct ArchiveCacheMeta
{
    std::string label;
    std::uint64_t size = 0;
    std::string identity;
    std::string state_key;
};

bool ReadArchiveCacheMeta(const std::filesystem::path &meta,
                          ArchiveCacheMeta &out)
{
    std::ifstream in(meta);
    if (!in)
        return false;
    std::string label;
    std::getline(in, label);
    std::uint64_t size = 0;
    if (!(in >> size))
        return false;
    in.ignore(std::numeric_limits<std::streamsize>::max(), '\n');
    std::string identity;
    std::getline(in, identity);
    std::string state_key;
    std::getline(in, state_key);
    if (state_key.empty())
        state_key = label;
    if (identity.empty() || label.empty())
        return false;
    out = {std::move(label), size, std::move(identity),
           std::move(state_key)};
    return true;
}

// Deletes the cache associated with one orphan archive target. Returns false
// only when the cache cannot be safely associated/deleted; the manifest/state
// index must then be retained.
bool DeleteOrphanCache(const SyncConfig &config,
                       const std::set<std::filesystem::path> &configured_targets,
                       const std::filesystem::path &target,
                       std::string_view key, std::uint64_t size,
                       std::string_view identity, std::string &error)
{
    const std::filesystem::path staging =
        TargetPolicy::staging_for(target);
    const std::filesystem::path part =
        std::filesystem::path(staging.string() + ".part");
    const std::filesystem::path meta =
        std::filesystem::path(part.string() + ".meta");
    const std::filesystem::path group =
        std::filesystem::path(target.string() + ".group.tmp");
    auto collides = [&](const std::filesystem::path &path) {
        return configured_targets.contains(path.lexically_normal());
    };
    if (collides(staging) || collides(part) || collides(meta) ||
        collides(group))
    {
        error = "refusing to clean cache that is another entry's target: " +
                target.string();
        return false;
    }

    std::error_code ec;
    if (std::filesystem::exists(group, ec))
    {
        if (!IsUnderRoot(config.options.root, group))
        {
            error = "refusing group cache outside sync root: " + group.string();
            return false;
        }
        std::vector<std::filesystem::path> member_stagings;
        for (const auto &entry :
             std::filesystem::directory_iterator(group, ec))
        {
            if (ec)
            {
                error = "cannot scan group cache: " + ec.message();
                return false;
            }
            if (!entry.is_regular_file(ec))
                continue;
            if (entry.path().extension() == ".part")
            {
                const std::filesystem::path member_meta =
                    std::filesystem::path(entry.path().string() + ".meta");
                if (!std::filesystem::exists(member_meta, ec))
                {
                    error = "cannot associate group cache without metadata: " +
                            entry.path().string();
                    return false;
                }
                continue;
            }
            if (entry.path().extension() != ".meta")
                continue;
            ArchiveCacheMeta cache;
            if (!ReadArchiveCacheMeta(entry.path(), cache))
            {
                error = "cannot read group cache metadata: " +
                        entry.path().string();
                return false;
            }
            if (cache.state_key != key)
                continue;
            if (cache.size != size || cache.identity != identity)
            {
                error = "group cache identity mismatch for " +
                        std::string(key);
                return false;
            }
            const std::filesystem::path archive_temp =
                entry.path().parent_path() /
                entry.path().filename().stem();
            const std::filesystem::path member_staging =
                archive_temp.parent_path() / archive_temp.stem();
            if (collides(member_staging) || collides(archive_temp) ||
                collides(entry.path()))
            {
                error = "refusing to clean group member that is another entry's target";
                return false;
            }
            member_stagings.push_back(member_staging);
        }
        if (ec)
        {
            error = "cannot scan group cache: " + ec.message();
            return false;
        }
        for (const auto &member_staging : member_stagings)
        {
            std::string remove_error;
            (void)RemoveExtractionStaging(member_staging, remove_error);
            if (!remove_error.empty())
            {
                error = std::move(remove_error);
                return false;
            }
        }
        // A group may still contain other live members. Only an empty group
        // root is removed; a scan with no matching member means there is no
        // cache for this key (other members remain untouched).
        std::error_code remove_ec;
        if (std::filesystem::is_directory(group, remove_ec) &&
            std::filesystem::is_empty(group, remove_ec))
            std::filesystem::remove(group, remove_ec);
        return true;
    }
    const bool has_part = std::filesystem::exists(part, ec);
    const bool has_meta = std::filesystem::exists(meta, ec);
    const bool has_staging = std::filesystem::exists(staging, ec);
    if (!has_part && !has_meta && !has_staging)
        return true;
    if (!IsUnderRoot(config.options.root, staging))
    {
        error = "refusing cache outside sync root: " + staging.string();
        return false;
    }
    if (has_part && !has_meta)
    {
        error = "cannot associate cache without metadata: " + part.string();
        return false;
    }
    if (has_meta)
    {
        ArchiveCacheMeta cache;
        if (!ReadArchiveCacheMeta(meta, cache))
        {
            error = "cannot read cache metadata: " + meta.string();
            return false;
        }
        if (cache.state_key != key || cache.size != size ||
            cache.identity != identity)
        {
            error = "cache identity mismatch for " + part.string();
            return false;
        }
    }
    std::string remove_error;
    (void)RemoveExtractionStaging(staging, remove_error);
    if (!remove_error.empty())
    {
        error = std::move(remove_error);
        return false;
    }
    return true;
}



} // namespace

bool PlanOrphanArchives(
    const SyncConfig &config, const StateStore &state,
    const ArchiveManifestStore &manifests,
    const std::set<std::string> &configured_archive_keys,
    OrphanArchivePlan &plan, std::string &error)
{
    plan.orphans.clear();
    const std::filesystem::path &root = config.options.root;
    std::map<std::pair<std::string, std::string>, OrphanArchive> orphans;
    auto add_orphan = [&](const std::filesystem::path &target,
                          const std::string &key, std::uint64_t size,
                          const std::string &identity,
                          const std::string &state_dest, bool from_state,
                          bool from_manifest) {
        const std::string target_key = target.lexically_normal().string();
        auto &item = orphans[{target_key, key}];
        item.target = target;
        item.key = key;
        item.size = size;
        item.identity = identity;
        if (from_state)
        {
            item.state_dest = state_dest;
            item.has_state = true;
        }
        if (from_manifest)
            item.has_manifest = true;
    };

    if (manifests.HasPath())
    {
        std::vector<ArchiveManifestStore::Record> records;
        std::string scan_error;
        if (!manifests.Scan(records, scan_error))
        {
            error = scan_error;
            return false;
        }
        for (const auto &record : records)
        {
            for (const auto &[key, entry] : record.entries)
            {
                if (configured_archive_keys.find(key) !=
                    configured_archive_keys.end())
                    continue;
                add_orphan(record.target, key, entry.size, entry.identity,
                           {}, false, true);
            }
        }
    }
    if (state.HasPath())
    {
        for (const auto &[dest, entries] : state.Archives())
        {
            for (const auto &[key, entry] : entries)
            {
                if (configured_archive_keys.find(key) !=
                    configured_archive_keys.end())
                    continue;
                add_orphan(root / dest, key, entry.size, entry.identity, dest,
                           true, false);
            }
        }
    }
    plan.orphans.reserve(orphans.size());
    for (auto &[id, orphan] : orphans)
    {
        (void)id;
        plan.orphans.push_back(std::move(orphan));
    }
    return true;
}

std::size_t ExecuteOrphanArchivePlan(
    const SyncConfig &config, StateStore &state,
    ArchiveManifestStore &manifests, const OrphanArchivePlan &plan,
    const std::set<std::filesystem::path> &configured_targets,
    const std::function<bool(std::string_view)> &still_configured,
    bool &state_changed, std::string &error)
{
    std::string local_error;
    for (const OrphanArchive &orphan : plan.orphans)
    {
        if (still_configured && still_configured(orphan.key))
            continue;
        std::string cache_error;
        if (!DeleteOrphanCache(config, configured_targets, orphan.target,
                               orphan.key, orphan.size, orphan.identity,
                               cache_error))
        {
            local_error = cache_error;
            continue;
        }
        // The cache is gone now; recheck once more before erasing the only
        // index that still points at the published target.
        if (still_configured && still_configured(orphan.key))
            continue;
        if (orphan.has_manifest)
        {
            std::string remove_error;
            if (!manifests.Remove(orphan.target, ArchiveKey(orphan.key),
                                  remove_error))
            {
                local_error = remove_error;
                continue;
            }
        }
        if (orphan.has_state)
        {
            state.EraseArchive(orphan.state_dest, orphan.key);
            state_changed = true;
        }
    }
    if (!local_error.empty())
        error = std::move(local_error);
    return 0;
}

std::size_t ReclaimOrphanArchives(
    const SyncConfig &config, StateStore &state,
    ArchiveManifestStore &manifests,
    const std::set<std::string> &configured_archive_keys,
    const std::set<std::filesystem::path> &configured_targets,
    const std::function<bool(std::string_view)> &still_configured,
    bool &state_changed, std::string &error)
{
    OrphanArchivePlan plan;
    if (!PlanOrphanArchives(config, state, manifests, configured_archive_keys,
                            plan, error))
        return 0;
    return ExecuteOrphanArchivePlan(config, state, manifests, plan,
                                    configured_targets, still_configured,
                                    state_changed, error);
}

} // namespace bucket_sync::maintenance_internal
