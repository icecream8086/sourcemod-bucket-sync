#include "bucket_sync/extension/run_controller.h"

#include "bucket_sync/async.h"
#include "bucket_sync/progress.h"

#include <chrono>
#include <iostream>
#include <latch>
#include <stdexcept>
#include <string_view>
#include <thread>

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
