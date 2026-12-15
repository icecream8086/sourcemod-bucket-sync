#include "bucket_sync/event_sink.h"

#include <cstdio>
#include <string>
#include <variant>
#include <vector>

namespace
{

class RecordingSink final : public bucket_sync::EventSink
{
public:
    void Publish(const bucket_sync::Event &event) override
    {
        events.push_back(event);
    }

    std::vector<bucket_sync::Event> events;
};

} // namespace

int main()
{
    RecordingSink sink;
    bucket_sync::ProgressTracker tracker;
    tracker.Begin(100, 2);
    tracker.FileStarted(0, 50);
    tracker.AddBytes(25);

    bucket_sync::ProgressEventAdapter progress(sink, tracker);
    progress.Capture();
    if (sink.events.size() != 1)
        return 1;
    const auto *progress_event =
        std::get_if<bucket_sync::ProgressEvent>(&sink.events.back());
    if (progress_event == nullptr || progress_event->snapshot.bytes_done != 25 ||
        progress_event->snapshot.files_total != 2)
        return 2;

    bucket_sync::ProgressSnapshot snapshot;
    snapshot.state = bucket_sync::SyncState::Running;
    snapshot.bytes_done = 75;
    progress.OnProgress(snapshot);
    if (sink.events.size() != 2)
        return 3;
    const auto *forwarded =
        std::get_if<bucket_sync::ProgressEvent>(&sink.events.back());
    if (forwarded == nullptr || forwarded->snapshot.bytes_done != 75)
        return 4;

    bucket_sync::MaintenanceReport report;
    report.removed = 1;
    report.issues.push_back({bucket_sync::MaintenanceIssueKind::Remove,
                             "addons/test", "cannot remove"});
    bucket_sync::MaintenanceEventAdapter maintenance(sink);
    maintenance.OnMaintenanceReport(report);
    if (sink.events.size() != 3)
        return 5;
    const auto *maintenance_event =
        std::get_if<bucket_sync::MaintenanceEvent>(&sink.events.back());
    if (maintenance_event == nullptr || maintenance_event->report.removed != 1 ||
        maintenance_event->report.issues.size() != 1)
        return 6;

    std::string logged;
    bucket_sync::FunctionLogEventSink log_sink(
        [&logged](std::string_view message) { logged = std::string(message); });
    log_sink.Publish(bucket_sync::LogEvent{bucket_sync::EventLevel::Info,
                                           "test", "hello event"});
    if (logged != "hello event")
        return 7;

    logged.clear();
    log_sink.Publish(bucket_sync::ProgressEvent{snapshot});
    if (!logged.empty())
        return 8;

    std::puts("event sink tests passed");
    return 0;
}
