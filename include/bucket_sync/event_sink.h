#pragma once

#include "bucket_sync/maintenance.h"
#include "bucket_sync/progress.h"

#include <cstdint>
#include <functional>
#include <string>
#include <string_view>
#include <utility>
#include <variant>

namespace bucket_sync
{

enum class EventLevel : std::uint8_t
{
    Info,
    Warning,
    Error,
};

struct LogEvent
{
    EventLevel level = EventLevel::Info;
    std::string source;
    std::string message;
};

struct ProgressEvent
{
    ProgressSnapshot snapshot;
};

struct MaintenanceEvent
{
    MaintenanceReport report;
};

using Event = std::variant<LogEvent, ProgressEvent, MaintenanceEvent>;

// Unified output port for logs, progress snapshots and maintenance reports.
// Concrete sinks may forward to Diagnostics, a log callback, or a recorder.
class EventSink
{
public:
    virtual ~EventSink() = default;
    virtual void Publish(const Event &event) = 0;
};

// Optional observer port for run lifecycle wiring. Implementing it does not
// require the caller to know about EventSink or concrete progress/log types.
class RunObserver
{
public:
    virtual ~RunObserver() = default;
    virtual void OnRunStarted() {}
    virtual void OnProgress(const ProgressSnapshot &snapshot)
    {
        (void)snapshot;
    }
    virtual void OnRunFinished(SyncState state) { (void)state; }
    virtual void OnMaintenanceReport(const MaintenanceReport &report)
    {
        (void)report;
    }
};

// Adapter for the existing LogFn callbacks.
class FunctionLogEventSink final : public EventSink
{
public:
    explicit FunctionLogEventSink(
        std::function<void(std::string_view)> callback)
        : callback_(std::move(callback))
    {
    }

    void Publish(const Event &event) override
    {
        const auto *log = std::get_if<LogEvent>(&event);
        if (log != nullptr && callback_)
            callback_(log->message);
    }

private:
    std::function<void(std::string_view)> callback_;
};

// Publishes a fresh snapshot or forwards a snapshot arriving through the
// RunObserver interface.
class ProgressEventAdapter final : public RunObserver
{
public:
    ProgressEventAdapter(EventSink &sink, const ProgressTracker &tracker)
        : sink_(sink), tracker_(tracker)
    {
    }

    void Capture()
    {
        sink_.Publish(ProgressEvent{tracker_.Snapshot()});
    }

    void OnProgress(const ProgressSnapshot &snapshot) override
    {
        sink_.Publish(ProgressEvent{snapshot});
    }

private:
    EventSink &sink_;
    const ProgressTracker &tracker_;
};

// Bridges maintenance reports into the same event stream.
class MaintenanceEventAdapter final : public RunObserver
{
public:
    explicit MaintenanceEventAdapter(EventSink &sink) : sink_(sink) {}

    void Publish(const MaintenanceReport &report)
    {
        sink_.Publish(MaintenanceEvent{report});
    }

    void OnMaintenanceReport(const MaintenanceReport &report) override
    {
        Publish(report);
    }

private:
    EventSink &sink_;
};

} // namespace bucket_sync
