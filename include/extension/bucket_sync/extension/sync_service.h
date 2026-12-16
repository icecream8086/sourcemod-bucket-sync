#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/clock.h"
#include "bucket_sync/event_sink.h"
#include "bucket_sync/extension/config_service.h"
#include "bucket_sync/extension/run_controller.h"
#include "bucket_sync/extension/sync_dependencies.h"
#include "bucket_sync/progress.h"

#include <string>
#include <utility>
#include <vector>

namespace bucket_sync
{

// Application service for one sync run. Backend/resolver construction and
// download orchestration live here; the SourceMod adapter only translates
// native calls and player state.
class SyncApplicationService
{
public:
    SyncApplicationService(ConfigService &config, ProgressTracker &progress,
                           RunController &runs, EventSink &events,
                           SyncDependencies dependencies,
                           const Clock &clock = SystemClockRef())
        : config_(config),
          progress_(progress),
          runs_(runs),
          events_(events),
          dependencies_(std::move(dependencies)),
          clock_(clock)
    {
    }

    // 0 blocked by players, 1 queued, -1 submit failed, 2 busy, 3 config/plan error.
    int Start(TaskExecutor &pool, bool force, std::vector<std::string> filters);
    void Cancel();
    void OnPlayerJoined();

private:
    void RunSync(const CancellationToken &token, const SyncConfig &config,
                 bool forced);
    void Log(EventLevel level, std::string message);

    ConfigService &config_;
    ProgressTracker &progress_;
    RunController &runs_;
    EventSink &events_;
    SyncDependencies dependencies_;
    const Clock &clock_;
};

} // namespace bucket_sync
