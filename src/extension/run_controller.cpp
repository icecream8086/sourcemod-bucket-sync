#include "bucket_sync/extension/run_controller.h"

#include "bucket_sync/async.h"

#include <utility>

namespace bucket_sync
{

int RunController::Start(WorkerPool &pool, ProgressTracker &progress,
                         bool forced,
                         std::function<void(CancellationToken &)> job)
{
    std::lock_guard lock(mutex_);
    if (state_ != State::Idle)
        return 2;

    state_ = State::Running;
    forced_ = forced;
    progress.Reset();
    progress.Begin(0, 0);
    token_ = std::make_shared<CancellationToken>();
    const std::shared_ptr<CancellationToken> token = token_;

    if (!pool.TrySubmit([this, token, job = std::move(job)](
                            CancellationToken &) {
            job(*token);
            Finish();
        }))
    {
        state_ = State::Idle;
        forced_ = false;
        token_.reset();
        progress.SetState(SyncState::Failed);
        return -1;
    }
    return 1;
}

int RunController::BeginMaintenance(WorkerPool &pool, std::function<void()> job)
{
    std::lock_guard lock(mutex_);
    if (state_ != State::Idle)
        return -1;
    state_ = State::Maintenance;
    if (!pool.TrySubmit([this, job = std::move(job)](CancellationToken &) {
            job();
            Finish();
        }))
    {
        state_ = State::Idle;
        return -1;
    }
    return 1;
}

bool RunController::Cancel(ProgressTracker &progress)
{
    std::lock_guard lock(mutex_);
    if (state_ != State::Running && state_ != State::Cancelling)
        return false;
    state_ = State::Cancelling;
    if (token_)
        token_->RequestCancel();
    progress.SetState(SyncState::Cancelling);
    return true;
}

RunController::PlayerJoin
RunController::OnPlayerJoined(ProgressTracker &progress)
{
    std::lock_guard lock(mutex_);
    if (state_ != State::Running)
        return PlayerJoin::Ignored;
    if (forced_)
        return PlayerJoin::ContinueForced;
    state_ = State::Cancelling;
    if (token_)
        token_->RequestCancel();
    progress.SetState(SyncState::Cancelling);
    return PlayerJoin::Cancel;
}

void RunController::Finish()
{
    std::lock_guard lock(mutex_);
    state_ = State::Idle;
    forced_ = false;
    token_.reset();
}

RunController::State RunController::Get() const
{
    std::lock_guard lock(mutex_);
    return state_;
}

bool RunController::IsIdle() const
{
    return Get() == State::Idle;
}

} // namespace bucket_sync
