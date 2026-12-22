#pragma once

#include "bucket_sync/maintenance.h"
#include "bucket_sync/ownership_repository.h"

#include <functional>
#include <string_view>

namespace bucket_sync
{

// Test-only convenience wrappers around the public two-phase maintenance API.
// Production callers compose an OwnershipRepository explicitly.
inline MaintenanceReport CleanupPartialFilesReport(
    const SyncConfig &config,
    const std::function<bool(std::string_view)> &still_configured = {})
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

inline MaintenanceReport PruneDownloadedFilesReport(const SyncConfig &config)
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
