#pragma once

#include "bucket_sync/extension/config_store.h"
#include "bucket_sync/extension/status_view_model.h"
#include "bucket_sync/progress.h"

namespace bucket_sync
{

// Application query boundary for native status reads. It performs snapshot
// lookup and local filesystem probes, returning plain view models.
class StatusQueryService
{
public:
    StatusQueryService(ConfigStore &config, ProgressTracker &progress)
        : config_(config), progress_(progress)
    {
    }

    [[nodiscard]] StatusViewModel Status() const;
    [[nodiscard]] FileStatusViewModel FileStatus(int index) const;

private:
    ConfigStore &config_;
    ProgressTracker &progress_;
};

} // namespace bucket_sync
