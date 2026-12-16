#include "bucket_sync/extension/maintenance.h"

#include "bucket_sync/config.h"
#include "bucket_sync/downloader.h"
#include "bucket_sync/ownership_repository.h"

#include <algorithm>
#include <filesystem>
#include <utility>
#include <vector>

namespace bucket_sync
{
namespace
{

bool MatchesKey(const SyncEntry &entry, std::string_view filter)
{
    const std::string source = SourceName(entry.source);
    if (source == filter)
        return true;
    if (const std::string *key = ObjectKeyOf(entry.source))
    {
        if (std::filesystem::path(*key).filename() == filter)
            return true;
    }
    const std::filesystem::path &dest = entry.destination.path;
    return dest.string() == filter || dest.filename() == filter;
}

bool MatchesDest(const SyncEntry &entry, std::string_view filter)
{
    const std::filesystem::path dest = entry.destination.path.lexically_normal();
    return dest.string() == filter || dest.filename() == filter;
}

} // namespace

MaintenanceService::MaintenanceService(ConfigStore &config,
                                       RunController &runs,
                                       Diagnostics &diagnostics,
                                       SyncDependencies::OwnershipFactory
                                           ownership_factory)
    : config_(config),
      runs_(runs),
      diagnostics_(diagnostics),
      ownership_factory_(std::move(ownership_factory))
{
}

int MaintenanceService::Clean(WorkerPool &pool, std::string filter)
{
    return runs_.BeginMaintenance(
        pool, [this, filter = std::move(filter)]() {
        ConfigError error;
        if (!config_.Load(error))
        {
            diagnostics_.Error("config error: " + error.Format());
            return;
        }
        auto config = config_.Snapshot();
        if (!config)
            return;
        if (!filter.empty())
            std::erase_if(config->files,
                          [&filter](const SyncEntry &entry) {
                              return !MatchesKey(entry, filter);
                          });
        const auto still_configured = [this](std::string_view key) {
            ConfigError reload_error;
            if (!config_.Load(reload_error))
                return true;
            auto snapshot = config_.Snapshot();
            if (!snapshot)
                return true;
            for (const SyncEntry &entry : snapshot->files)
            {
                if (entry.extract != ExtractMode::None &&
                    SourceName(entry.source) == key)
                    return true;
            }
            return false;
        };
        const Result<CleanPlan> plan = PlanClean(*config);
        if (!plan)
        {
            diagnostics_.Error("clean plan: " + plan.error().Format());
            return;
        }
        OwnershipUnitOfWork ownership(
            ownership_factory_(config->options.state_path));
        Result<void> opened = ownership.Open();
        if (!opened)
        {
            diagnostics_.Error("clean state: " + opened.error().Format());
            return;
        }
        const MaintenanceReport report =
            ExecuteClean(*plan, ownership, still_configured);
        if (!report.Ok())
            diagnostics_.Error("clean: " + report.Summary());
        else
            diagnostics_.Info("clean removed " + std::to_string(report.removed) +
                              " file(s)");
        },
        [this](std::string_view message) {
            diagnostics_.Error("clean worker: " + std::string(message));
        });
}

int MaintenanceService::Prune(WorkerPool &pool, std::string filter)
{
    return runs_.BeginMaintenance(
        pool, [this, filter = std::move(filter)]() {
        ConfigError error;
        if (!config_.Load(error))
        {
            diagnostics_.Error("config error: " + error.Format());
            return;
        }
        auto config = config_.Snapshot();
        if (!config)
            return;
        if (!filter.empty())
            std::erase_if(config->files,
                          [&filter](const SyncEntry &entry) {
                              return !MatchesDest(entry, filter);
                          });
        const Result<PrunePlan> plan = PlanPrune(*config);
        if (!plan)
        {
            diagnostics_.Error("prune plan: " + plan.error().Format());
            return;
        }
        OwnershipUnitOfWork ownership(
            ownership_factory_(config->options.state_path));
        Result<void> opened = ownership.Open();
        if (!opened)
        {
            diagnostics_.Error("prune state: " + opened.error().Format());
            return;
        }
        const MaintenanceReport report = ExecutePrune(*plan, ownership);
        if (!report.Ok())
            diagnostics_.Error("prune: " + report.Summary());
        else
            diagnostics_.Info("prune removed " + std::to_string(report.removed) +
                              " file(s)");
        },
        [this](std::string_view message) {
            diagnostics_.Error("prune worker: " + std::string(message));
        });
}

int MaintenanceService::ResetConf(WorkerPool &pool)
{
    return runs_.BeginMaintenance(
        pool, [this]() {
        std::filesystem::path map_path =
            config_.GameRoot() / "left4dead2/addons/sync_map.toml";
        auto cached = config_.Snapshot();
        if (cached)
        {
            map_path = cached->options.map.is_absolute()
                           ? cached->options.map
                           : config_.GameRoot() / cached->options.map;
        }

        std::error_code ec;
        std::filesystem::create_directories(
            config_.ConfigPath().parent_path(), ec);
        std::filesystem::create_directories(map_path.parent_path(), ec);

        ConfigError error;
        const bool config_ok =
            WriteDefaultConfig(config_.ConfigPath(), error, true);
        const bool map_ok = WriteDefaultSyncMap(map_path, error, true);
        config_.Reset();

        if (!config_ok || !map_ok)
            diagnostics_.Error("resetconf: " + error.Format());
        else
            diagnostics_.Info("resetconf: wrote " +
                              config_.ConfigPath().string() + " and " +
                              map_path.string());
        },
        [this](std::string_view message) {
            diagnostics_.Error("maintenance worker: " + std::string(message));
        });
}

} // namespace bucket_sync
