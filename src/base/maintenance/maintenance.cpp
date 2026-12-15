#include "bucket_sync/maintenance.h"

#include "bucket_sync/archive_manifest.h"
#include "bucket_sync/download/target_policy.h"
#include "bucket_sync/maintenance/archive_gc.h"
#include "bucket_sync/maintenance/fs_ops.h"
#include "bucket_sync/ownership_repository.h"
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

void AddIssue(MaintenanceReport &report, MaintenanceIssueKind kind,
              std::string context, std::string message)
{
    if (message.empty())
        return;
    report.issues.push_back(
        {kind, std::move(context), std::move(message)});
}

} // namespace

Result<CleanPlan> PlanClean(const SyncConfig &config)
{
    if (config.options.root.empty())
        return Fail(ErrorKind::InvalidArgument,
                    "clean plan requires a game root");
    CleanPlan plan;
    TargetPolicy targets(config);
    for (const SyncEntry &entry : config.files)
    {
        const std::filesystem::path target = targets.target(entry);
        plan.configured_targets.insert(target.lexically_normal());
        if (entry.extract != ExtractMode::None)
            plan.configured_archive_keys.insert(SourceName(entry.source));
        if (entry.destination.kind == DestinationKind::Directory)
            plan.collections.push_back(
                config.options.root / entry.destination.path);
    }
    plan.config = config;
    return plan;
}

Result<PrunePlan> PlanPrune(const SyncConfig &config)
{
    if (config.options.root.empty())
        return Fail(ErrorKind::InvalidArgument,
                    "prune plan requires a game root");
    PrunePlan plan;
    plan.config = config;
    return plan;
}

MaintenanceReport ExecuteClean(
    const CleanPlan &plan, OwnershipUnitOfWork &ownership,
    const std::function<bool(std::string_view)> &still_configured)
{
    const SyncConfig &config = plan.config;
    MaintenanceReport report;
    std::size_t removed = 0;
    const std::filesystem::path &root = config.options.root;
    TargetPolicy targets(config);

    // Remote collection parts are committed independently, so the entries
    // alone cannot name their sidecars. The state manifest records every part
    // with its URL as identity; use those destinations to find the leftovers.
    StateStore &state = ownership.State();
    std::vector<std::string> remote_targets;
    for (const auto &[dest, record] : state.Entries())
    {
        if (IsRemotePartKey(record.key))
            remote_targets.push_back(dest);
    }

    ArchiveManifestStore manifests = ownership.Manifests();
    bool archive_state_changed = false;
    std::string archive_error;
    const std::size_t reclaimed = ReclaimOrphanArchives(
        config, state, manifests, plan.configured_archive_keys,
        plan.configured_targets,
        still_configured, archive_state_changed, archive_error);
    AddIssue(report, MaintenanceIssueKind::ArchiveManifest, "archive gc",
             std::move(archive_error));
    removed += reclaimed;
    for (const SyncEntry &entry : config.files)
    {
        const std::filesystem::path target = targets.target(entry);
        if (entry.destination.kind == DestinationKind::File)
        {
            // File destinations own the sidecars next to the target file.
            for (const auto &path : PartialSidecars(target))
            {
                std::string sidecar_error;
                removed += RemoveSidecar(path, sidecar_error);
                AddIssue(report, MaintenanceIssueKind::Remove, path.string(),
                         std::move(sidecar_error));
            }
            continue;
        }

        // Directory destinations own their extraction staging directory; the
        // files inside the destination are never touched by clean.
        const auto staging = TargetPolicy::staging_for(target);
        const auto merge = TargetPolicy::merge_for(target);
        const auto group = std::filesystem::path(target.string() + ".group.tmp");
        const auto remove_staging = [&](const std::filesystem::path &path) {
            if (plan.configured_targets.contains(path.lexically_normal()))
            {
                AddIssue(report, MaintenanceIssueKind::Ownership, path.string(),
                         "refusing to clean a staging path that is another "
                         "entry's target");
                return std::size_t{0};
            }
            std::string staging_error;
            const std::size_t count =
                RemoveExtractionStaging(path, staging_error);
            AddIssue(report, MaintenanceIssueKind::Remove, path.string(),
                     std::move(staging_error));
            return count;
        };
        removed += remove_staging(staging);
        removed += remove_staging(merge);
        removed += remove_staging(group);
    }

    // Only clean sidecars that belong to a configured directory destination;
    // a stale manifest must not reach outside the sync map.
    for (const std::string &dest : remote_targets)
    {
        const std::filesystem::path target = root / std::filesystem::path(dest);
        const bool in_collection =
            std::any_of(plan.collections.begin(), plan.collections.end(),
                        [&](const std::filesystem::path &dir) {
                            return IsUnderRoot(dir, target);
                        });
        if (!in_collection)
            continue;
        for (const auto &path : PartialSidecars(target))
        {
            std::string sidecar_error;
            removed += RemoveSidecar(path, sidecar_error);
            AddIssue(report, MaintenanceIssueKind::Remove, path.string(),
                     std::move(sidecar_error));
        }
    }
    if (archive_state_changed)
    {
        Result<void> saved = ownership.Commit();
        if (!saved)
            AddIssue(report, MaintenanceIssueKind::Save, "state",
                     saved.error().Format());
    }
    report.removed = removed;
    return report;
}

MaintenanceReport ExecutePrune(const PrunePlan &plan,
                               OwnershipUnitOfWork &ownership)
{
    const SyncConfig &config = plan.config;
    MaintenanceReport report;
    std::size_t removed = 0;
    const std::filesystem::path &root = config.options.root;
    TargetPolicy targets(config);

    StateStore &state = ownership.State();
    const bool state_loaded = ownership.HasPath();
    bool state_changed = false;

    for (const SyncEntry &entry : config.files)
    {
        const std::filesystem::path target = targets.target(entry);
        if (entry.destination.kind == DestinationKind::File)
        {
            std::error_code ec;
            if (std::filesystem::remove(target, ec))
                ++removed;
            else if (ec)
                AddIssue(report, MaintenanceIssueKind::Remove,
                         target.string(),
                         "cannot remove target: " + ec.message());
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
            ArchiveManifestStore manifests = ownership.Manifests();
            StateStore::ArchiveEntries manifest_entries;
            if (manifests.HasPath())
            {
                Result<StateStore::ArchiveEntries> loaded_manifest =
                    ownership.LoadArchiveManifest(target);
                if (!loaded_manifest)
                {
                    AddIssue(report, MaintenanceIssueKind::ArchiveManifest,
                             target.string(), loaded_manifest.error().Format());
                    continue;
                }
                manifest_entries = std::move(*loaded_manifest);
            }
            std::string manifest_error;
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

                TargetGeneration target_generation;
                if (!ReadArchiveGenerationMarker(target, target_generation,
                                                 manifest_error))
                {
                    AddIssue(report, MaintenanceIssueKind::ArchiveManifest,
                             target.string(),
                             "cannot read archive generation: " +
                                 manifest_error);
                    continue;
                }
                bool generation_ok = true;
                for (const std::string &key : keys)
                {
                    const auto found = records->find(key);
                    if (found == records->end() || !found->second.managed_files)
                        continue;
                    if (found->second.target_generation.Empty() ||
                        found->second.target_generation != target_generation)
                    {
                        AddIssue(report,
                                 MaintenanceIssueKind::GenerationMismatch,
                                 target.string(),
                                 "archive manifest generation mismatch");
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
                            AddIssue(report, MaintenanceIssueKind::Ownership,
                                     target.string(),
                                     "refusing archive prune path outside "
                                     "target: " +
                                         path.string());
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
                                    AddIssue(report,
                                             MaintenanceIssueKind::Ownership,
                                             target.string(),
                                             "archive manifest object changed: " +
                                                 path.string());
                                    failed = true;
                                    continue;
                                }
                            }
                            if (std::filesystem::remove(path, ec))
                                ++removed;
                            else if (ec)
                            {
                                AddIssue(report,
                                         MaintenanceIssueKind::Remove,
                                         target.string(),
                                         "cannot remove " + path.string() +
                                             ": " + ec.message());
                                failed = true;
                            }
                        }
                        else if (ec)
                        {
                            AddIssue(report,
                                     MaintenanceIssueKind::Remove,
                                     target.string(),
                                     "cannot inspect " + path.string() + ": " +
                                         ec.message());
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
                        if (!manifests.Remove(target, ArchiveKey(key),
                                              remove_error))
                        {
                            AddIssue(report,
                                     MaintenanceIssueKind::ArchiveManifest,
                                     target.string(), std::move(remove_error));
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
            AddIssue(report, MaintenanceIssueKind::Ownership, target.string(),
                     "refusing to prune archive dest without a managed "
                     "manifest");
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
                    AddIssue(report, MaintenanceIssueKind::Remove,
                             target.string(),
                             "cannot remove " + path.string() + ": " +
                                 ec.message());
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
        Result<void> saved = ownership.Commit();
        if (!saved)
            AddIssue(report, MaintenanceIssueKind::Save, "state",
                     saved.error().Format());
    }
    report.removed = removed;
    return report;
}

std::string MaintenanceReport::Summary() const
{
    std::string text;
    for (const MaintenanceIssue &issue : issues)
    {
        if (!text.empty())
            text += "; ";
        if (!issue.context.empty())
            text += issue.context + ": ";
        text += issue.message;
    }
    return text;
}

MaintenanceReport CleanupPartialFilesReport(
    const SyncConfig &config,
    const std::function<bool(std::string_view)> &still_configured)
{
    const Result<CleanPlan> plan = PlanClean(config);
    if (!plan)
    {
        MaintenanceReport report;
        report.issues.push_back(
            {MaintenanceIssueKind::Other, "clean plan", plan.error().Format()});
        return report;
    }
    OwnershipUnitOfWork ownership(
        OwnershipRepository(config.options.state_path));
    Result<void> opened = ownership.Open();
    if (!opened)
    {
        MaintenanceReport report;
        report.issues.push_back(
            {MaintenanceIssueKind::StateManifest, "state",
             opened.error().Format()});
        return report;
    }
    return ExecuteClean(*plan, ownership, still_configured);
}

MaintenanceReport PruneDownloadedFilesReport(const SyncConfig &config)
{
    const Result<PrunePlan> plan = PlanPrune(config);
    if (!plan)
    {
        MaintenanceReport report;
        report.issues.push_back(
            {MaintenanceIssueKind::Other, "prune plan", plan.error().Format()});
        return report;
    }
    OwnershipUnitOfWork ownership(
        OwnershipRepository(config.options.state_path));
    Result<void> opened = ownership.Open();
    if (!opened)
    {
        MaintenanceReport report;
        report.issues.push_back(
            {MaintenanceIssueKind::StateManifest, "state",
             opened.error().Format()});
        return report;
    }
    return ExecutePrune(*plan, ownership);
}


} // namespace bucket_sync
