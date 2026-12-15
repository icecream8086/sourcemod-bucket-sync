#include "bucket_sync/maintenance.h"

#include "bucket_sync/archive_manifest.h"
#include "bucket_sync/download/target_policy.h"
#include "bucket_sync/maintenance/archive_gc.h"
#include "bucket_sync/maintenance/fs_ops.h"
#include "bucket_sync/sha256.h"
#include "bucket_sync/state_store.h"

#include <algorithm>
#include <array>
#include <filesystem>
#include <fstream>
#include <limits>
#include <map>
#include <set>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace bucket_sync
{
namespace
{

using namespace maintenance_internal;

} // namespace

std::size_t CleanupPartialFiles(
    const SyncConfig &config, std::string &error,
    const std::function<bool(std::string_view)> &still_configured)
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

    std::set<std::string> configured_archive_keys;
    for (const SyncEntry &entry : config.files)
    {
        if (entry.extract != ExtractMode::None)
            configured_archive_keys.insert(SourceName(entry.source));
    }

    std::set<std::filesystem::path> configured_targets;
    for (const SyncEntry &entry : config.files)
        configured_targets.insert(targets.target(entry).lexically_normal());

    ArchiveManifestStore manifests(
        ArchiveManifestDirectory(config.options.state_path));
    bool archive_state_changed = false;
    const std::size_t reclaimed = ReclaimOrphanArchives(
        config, state, manifests, configured_archive_keys, configured_targets,
        still_configured, archive_state_changed, cleanup_error);
    removed += reclaimed;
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
        const auto staging = TargetPolicy::staging_for(target);
        const auto merge = TargetPolicy::merge_for(target);
        const auto group = std::filesystem::path(target.string() + ".group.tmp");
        const auto remove_staging = [&](const std::filesystem::path &path) {
            if (configured_targets.contains(path.lexically_normal()))
            {
                cleanup_error = "refusing to clean a staging path that is "
                                "another entry's target: " + path.string();
                return std::size_t{0};
            }
            return RemoveExtractionStaging(path, cleanup_error);
        };
        removed += remove_staging(staging);
        removed += remove_staging(merge);
        removed += remove_staging(group);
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
    if (archive_state_changed)
    {
        std::string save_error;
        if (!state.Save(save_error))
            cleanup_error = "cannot save state manifest after archive GC: " +
                            save_error;
    }
    if (!cleanup_error.empty())
        error = std::move(cleanup_error);
    return removed;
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

            const StateStore::ArchiveEntries *records = nullptr;
            ArchiveManifestStore manifests(
                ArchiveManifestDirectory(config.options.state_path));
            StateStore::ArchiveEntries manifest_entries;
            std::string manifest_error;
            if (manifests.HasPath() &&
                !manifests.Load(target, manifest_entries, manifest_error))
            {
                prune_error = "cannot read archive manifest: " + manifest_error;
                continue;
            }
            if (!manifest_entries.empty())
                records = &manifest_entries;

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

                std::string target_generation;
                if (!ReadArchiveGenerationMarker(target, target_generation,
                                                 manifest_error))
                {
                    prune_error = manifest_error;
                    continue;
                }
                bool generation_ok = true;
                for (const std::string &key : keys)
                {
                    const auto found = records->find(key);
                    if (found == records->end() || !found->second.managed_files)
                        continue;
                    if (found->second.target_generation.empty() ||
                        found->second.target_generation != target_generation)
                    {
                        prune_error =
                            "archive manifest generation mismatch for " +
                            target.string();
                        generation_ok = false;
                        break;
                    }
                }
                if (!generation_ok)
                    continue;

                bool failed = false;
                bool any_managed = false;
                std::set<std::filesystem::path> owned_dirs;
                for (const std::string &key : keys)
                {
                    const auto found = records->find(key);
                    if (found == records->end() || !found->second.managed_files)
                        continue;
                    any_managed = true;
                    for (const auto &[name, file] : found->second.files)
                    {
                        const std::filesystem::path path = target / name;
                        if (!IsSafeRemovePath(target, path))
                        {
                            prune_error = "refusing archive prune path outside target: " +
                                    path.string();
                            failed = true;
                            continue;
                        }
                        if (file.directory)
                        {
                            owned_dirs.insert(path.lexically_normal());
                            continue;
                        }
                        std::error_code ec;
                        if (std::filesystem::is_regular_file(path, ec))
                        {
                            // A crash after publishing a new target but before
                            // committing its manifest leaves the old manifest
                            // pointing at a path whose bytes changed. Refuse to
                            // delete that object rather than mistaking it for
                            // manifest-owned content.
                            if (!file.sha256.empty())
                            {
                                std::string hash_error;
                                const std::string actual =
                                    Sha256::FileHex(path.string(), hash_error);
                                if (!hash_error.empty() ||
                                    actual != file.sha256)
                                {
                                    prune_error =
                                        "archive manifest object changed: " +
                                        path.string();
                                    failed = true;
                                    continue;
                                }
                            }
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

                std::vector<std::filesystem::path> dirs(owned_dirs.begin(),
                                                        owned_dirs.end());
                std::sort(dirs.begin(), dirs.end(),
                          [](const auto &a, const auto &b) {
                              return a.string().size() > b.string().size();
                          });
                for (const auto &dir : dirs)
                {
                    if (dir == target || !IsSafeRemovePath(target, dir))
                        continue;
                    std::error_code ec;
                    if (std::filesystem::is_directory(dir, ec) &&
                        std::filesystem::is_empty(dir, ec))
                        std::filesystem::remove(dir, ec);
                }

                if (any_managed && !failed)
                {
                    for (const std::string &key : keys)
                    {
                        std::string remove_error;
                        if (!manifests.Remove(target, key, remove_error))
                        {
                            prune_error = remove_error;
                            failed = true;
                            break;
                        }
                    }
                    if (!failed)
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
                }
                if (any_managed)
                    continue;
            }

            // No managed manifest means there is no ownership proof for the
            // directory contents. Refuse even for an explicit dedicated
            // subdirectory: an unrelated VPK must never be swept up by a
            // whole-tree delete.
            prune_error = "refusing to prune archive dest " + target.string() +
                    " without a managed manifest";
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
            if (!IsSafeRemovePath(target, path))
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


} // namespace bucket_sync
