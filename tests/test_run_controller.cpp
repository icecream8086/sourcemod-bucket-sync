#include "bucket_sync/extension/run_controller.h"

#include "bucket_sync/async.h"
#include "bucket_sync/event_sink.h"
#include "bucket_sync/progress.h"

#include <chrono>
#include <iostream>
#include <latch>
#include <stdexcept>
#include <string_view>
#include <thread>
#include <utility>
#include <variant>
#include <vector>

namespace
{

int g_failures = 0;

void Check(bool condition, std::string_view what)
{
    if (!condition)
    {
        std::cerr << "FAIL: " << what << '\n';
        ++g_failures;
    }
}

void WaitIdle(bucket_sync::RunController &runs)
{
    for (int i = 0; i < 500; ++i)
    {
        if (runs.IsIdle())
            return;
        std::this_thread::sleep_for(std::chrono::milliseconds(2));
    }
}

class RecordingSink final : public bucket_sync::EventSink
{
public:
    void Publish(const bucket_sync::Event &event) override
    {
        events.push_back(event);
    }

    std::vector<bucket_sync::Event> events;
};

class DeferredExecutor final : public bucket_sync::TaskExecutor
{
public:
    bool Submit(Task task) override
    {
        tasks_.push_back(std::move(task));
        return true;
    }

    void RequestStop() override {}
    void Join() override {}

    bool RunOne()
    {
        if (tasks_.empty())
            return false;
        Task task = std::move(tasks_.front());
        tasks_.erase(tasks_.begin());
        task(token_);
        return true;
    }

private:
    std::vector<Task> tasks_;
    bucket_sync::CancellationToken token_;
};

} // namespace

int main()
{
    bucket_sync::WorkerPool pool(1, 8);
    bucket_sync::ProgressTracker progress;
    bucket_sync::RunController runs;

    std::latch reported(1);
    const int started = runs.Start(
        pool, progress, false,
        [](bucket_sync::CancellationToken &) {
            throw std::runtime_error("sync boom");
        },
        [&](std::string_view message) {
            Check(message.find("sync boom") != std::string_view::npos,
                  "sync exception reaches handler");
            reported.count_down();
        });
    Check(started == 1, "sync job accepted");
    reported.wait();
    WaitIdle(runs);
    Check(runs.IsIdle(), "run controller returns to Idle after throw");
    Check(progress.Snapshot().state == bucket_sync::SyncState::Failed,
          "sync exception marks progress failed");

    std::latch maintenance_reported(1);
    const int maintenance = runs.BeginMaintenance(
        pool,
        [] { throw std::runtime_error("maintenance boom"); },
        [&](std::string_view message) {
            Check(message.find("maintenance boom") != std::string_view::npos,
                  "maintenance exception reaches handler");
            maintenance_reported.count_down();
        });
    Check(maintenance == 1, "maintenance job accepted");
    maintenance_reported.wait();
    WaitIdle(runs);
    Check(runs.IsIdle(),
          "run controller returns to Idle after maintenance throw");

    DeferredExecutor executor;
    RecordingSink events;
    bucket_sync::ProgressTracker observed_progress;
    bucket_sync::RunController observed(&events);
    bool ran = false;
    bool saw_cancel = false;
    const int observed_start = observed.Start(
        executor, observed_progress, false,
        [&](bucket_sync::CancellationToken &token) {
            ran = true;
            saw_cancel = token.IsCancelled();
        });
    Check(observed_start == 1, "run controller accepts injected executor");
    Check(observed.Cancel(observed_progress), "cancel accepted while deferred");
    observed_progress.FileStarted(0, 100, "maps/injected.vpk");
    Check(observed_progress.Snapshot().state ==
              bucket_sync::SyncState::Cancelling,
          "cancel updates progress state");
    Check(executor.RunOne(), "deferred task executed");
    WaitIdle(observed);
    Check(ran && saw_cancel, "deferred job observed cancellation token");
    Check(events.events.size() >= 2 &&
              std::holds_alternative<bucket_sync::ProgressEvent>(
                  events.events.front()) &&
              std::holds_alternative<bucket_sync::ProgressEvent>(
                  events.events.back()),
          "run controller publishes progress events through EventSink");

    pool.RequestStop();
    pool.Join();

    if (g_failures != 0)
    {
        std::cerr << g_failures << " test(s) failed\n";
        return 1;
    }
    std::cout << "run controller tests passed\n";
    return 0;
}
