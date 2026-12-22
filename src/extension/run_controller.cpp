#include "bucket_sync/extension/run_controller.h"

#include "bucket_sync/async.h"
#include "bucket_sync/event_sink.h"

#include <utility>

namespace bucket_sync
{

void RunController::PublishProgress(const ProgressTracker &progress) const
{
    if (events_ != nullptr)
        events_->Publish(ProgressEvent{progress.Snapshot()});
}

int RunController::Start(TaskExecutor &pool, ProgressTracker &progress,
                         bool forced,
                         std::function<void(CancellationToken &)> job,
                         ExceptionHandler on_exception)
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

    if (!pool.Submit([this, token, job = std::move(job),
                         progress_ptr = &progress,
                         on_exception = std::move(on_exception)](
                            CancellationToken &) {
            RunGuarded(
                "sync job",
                [&] { job(*token); },
                [progress_ptr,
                 on_exception = std::move(on_exception)](std::string_view message) {
                    progress_ptr->SetState(SyncState::Failed);
                    if (on_exception)
                        on_exception(message);
                });
            Finish();
        }))
    {
        state_ = State::Idle;
        forced_ = false;
        token_.reset();
        progress.SetState(SyncState::Failed);
        PublishProgress(progress);
        return -1;
    }
    PublishProgress(progress);
    return 1;
}

int RunController::BeginMaintenance(TaskExecutor &pool, std::function<void()> job,
                                    ExceptionHandler on_exception)
{
    std::lock_guard lock(mutex_);
    if (state_ != State::Idle)
        return -1;
    state_ = State::Maintenance;
    if (!pool.Submit([this, job = std::move(job),
                         on_exception = std::move(on_exception)](
                            CancellationToken &) {
            RunGuarded("maintenance job", job,
                       std::move(on_exception));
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
    PublishProgress(progress);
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
    PublishProgress(progress);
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
