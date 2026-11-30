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
