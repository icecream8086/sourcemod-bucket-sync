#pragma once

#include "bucket_sync/config.h"
#include "bucket_sync/result.h"

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <set>
#include <string>
#include <string_view>
#include <vector>

namespace bucket_sync
{

class OwnershipUnitOfWork;

enum class MaintenanceIssueKind : std::uint8_t
{
    Other,
    StateManifest,
    ArchiveManifest,
    GenerationMismatch,
    Ownership,
    Remove,
    Save,
};

struct MaintenanceIssue
{
    MaintenanceIssueKind kind = MaintenanceIssueKind::Other;
    std::string context;
    std::string message;
};

struct MaintenanceReport
{
    std::size_t removed = 0;
    std::vector<MaintenanceIssue> issues;

    [[nodiscard]] bool Ok() const noexcept { return issues.empty(); }
    [[nodiscard]] std::string Summary() const;
};

// Read-only plans. A plan captures the target set; execution is the only
// phase allowed to remove files or save ownership state.
struct CleanPlan
{
    SyncConfig config;
    std::set<std::filesystem::path> configured_targets;
    std::set<std::string> configured_archive_keys;
    std::vector<std::filesystem::path> collections;
};

struct PrunePlan
{
    SyncConfig config;
};

[[nodiscard]] Result<CleanPlan> PlanClean(const SyncConfig &config);
[[nodiscard]] Result<PrunePlan> PlanPrune(const SyncConfig &config);

// Removes stale .part / .part.bitmap / .part.sha256 / .part.durable files and
// extraction staging for every configured entry. Never touches final targets.
// `still_configured` is an optional late recheck before destructive GC.
[[nodiscard]] MaintenanceReport ExecuteClean(
    const CleanPlan &plan, OwnershipUnitOfWork &ownership,
    const std::function<bool(std::string_view)> &still_configured = {});

// Prunes final targets for configured entries. File targets are exact; archive
// and remote collection targets delete only manifest-owned objects.
[[nodiscard]] MaintenanceReport ExecutePrune(
    const PrunePlan &plan, OwnershipUnitOfWork &ownership);

[[nodiscard]] MaintenanceReport CleanupPartialFilesReport(
    const SyncConfig &config,
    const std::function<bool(std::string_view)> &still_configured = {});

[[nodiscard]] MaintenanceReport PruneDownloadedFilesReport(
    const SyncConfig &config);

} // namespace bucket_sync
