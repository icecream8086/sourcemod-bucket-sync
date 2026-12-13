#include "bucket_sync/progress.h"

#include <iostream>
#include <string_view>

int main()
{
    bucket_sync::ProgressTracker tracker;
    tracker.Begin(1000, 2);
    tracker.AddBytes(250);
    tracker.FileFinished();

    const auto snapshot = tracker.Snapshot();
    if (snapshot.state != bucket_sync::SyncState::Running ||
        snapshot.Percent() != 25.0 || snapshot.files_done != 1)
    {
        std::cerr << "FAIL: progress snapshot\n";
        return 1;
    }

    tracker.Reset();
    tracker.Begin(1000, 2);
    tracker.AddBytes(900);
    tracker.FileStartedAdjustTotal(1, 400);
    const auto adjusted = tracker.Snapshot();
    if (adjusted.bytes_total != 1300 ||
        adjusted.Percent() > 100.0)
    {
        std::cerr << "FAIL: archive total adjustment\n";
        return 1;
    }
    tracker.AddBytes(400);
    if (tracker.Snapshot().Percent() != 100.0)
    {
        std::cerr << "FAIL: percent after adjustment\n";
        return 1;
    }

    tracker.Reset();
    tracker.Begin(100, 1);
    tracker.AddBytes(250);
    if (tracker.Snapshot().Percent() != 100.0)
    {
        std::cerr << "FAIL: percent clamp\n";
        return 1;
    }

    tracker.Reset();
    tracker.Begin(1000, 2);
    tracker.FileStarted(0, 400);
    tracker.AddBytes(100);
    const auto file_snapshot = tracker.Snapshot();
    if (file_snapshot.CurrentFilePercent() != 25.0 ||
        file_snapshot.current_file_bytes_done != 100 ||
        file_snapshot.current_file_bytes_total != 400)
    {
        std::cerr << "FAIL: per-file progress\n";
        return 1;
    }

    tracker.SetState(bucket_sync::SyncState::Cancelling);
    if (bucket_sync::ToString(tracker.Snapshot().state) != "cancelling")
    {
        std::cerr << "FAIL: state string\n";
        return 1;
    }

    tracker.Reset();
    if (tracker.Snapshot().state != bucket_sync::SyncState::Idle)
    {
        std::cerr << "FAIL: reset\n";
        return 1;
    }

    std::cout << "progress tests passed\n";
    return 0;
}
