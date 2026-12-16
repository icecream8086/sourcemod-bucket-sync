#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/event_sink.h"
#include "bucket_sync/extension/config_store.h"
#include "bucket_sync/extension/run_controller.h"
#include "bucket_sync/extension/sync_dependencies.h"

#include <string>

namespace bucket_sync
{

// Clean / prune / resetconf maintenance commands. It owns their config
// snapshots and worker jobs; the SDK bridge only forwards natives.
class MaintenanceService
{
public:
    MaintenanceService(ConfigStore &config, RunController &runs,
                       EventSink &events,
                       SyncDependencies::OwnershipFactory ownership_factory);

    int Clean(TaskExecutor &pool, std::string filter = {});
    int Prune(TaskExecutor &pool, std::string filter = {});
    int ResetConf(TaskExecutor &pool);

private:
    void Log(EventLevel level, std::string message);
    void PublishReport(const MaintenanceReport &report);

    ConfigStore &config_;
    RunController &runs_;
    EventSink &events_;
    SyncDependencies::OwnershipFactory ownership_factory_;
};

} // namespace bucket_sync
