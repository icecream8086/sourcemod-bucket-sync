#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/extension/config_store.h"
#include "bucket_sync/extension/diagnostics.h"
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
                       Diagnostics &diagnostics,
                       SyncDependencies::OwnershipFactory ownership_factory);

    int Clean(WorkerPool &pool, std::string filter = {});
    int Prune(WorkerPool &pool, std::string filter = {});
    int ResetConf(WorkerPool &pool);

private:
    ConfigStore &config_;
    RunController &runs_;
    Diagnostics &diagnostics_;
    SyncDependencies::OwnershipFactory ownership_factory_;
};

} // namespace bucket_sync
