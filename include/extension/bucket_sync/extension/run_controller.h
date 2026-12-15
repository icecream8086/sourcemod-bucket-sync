#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/progress.h"

#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>

namespace bucket_sync
{

class WorkerPool;

// Owns the run/maintenance state machine, worker submission and the active
// cancellation token. It does not know config/download details.
class RunController
{
public:
    enum class State : std::uint8_t
    {
        Idle,
        Running,
        Cancelling,
        Maintenance,
    };

    enum class PlayerJoin
    {
        Ignored,
        ContinueForced,
        Cancel,
    };

    // 1 queued, 0 blocked by players (checked by caller), -1 submit failed,
    // 2 already running.
    int Start(WorkerPool &pool, ProgressTracker &progress, bool forced,
              std::function<void(CancellationToken &)> job,
              ExceptionHandler on_exception = {});

    // 1 queued, -1 busy/submit failed.
    int BeginMaintenance(WorkerPool &pool, std::function<void()> job,
                         ExceptionHandler on_exception = {});

    bool Cancel(ProgressTracker &progress);
    PlayerJoin OnPlayerJoined(ProgressTracker &progress);
    void Finish();

    [[nodiscard]] State Get() const;
    [[nodiscard]] bool IsIdle() const;

private:
    mutable std::mutex mutex_;
    State state_ = State::Idle;
    bool forced_ = false;
    std::shared_ptr<CancellationToken> token_;
};

} // namespace bucket_sync
