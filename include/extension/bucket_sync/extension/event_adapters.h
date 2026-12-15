#pragma once

#include "bucket_sync/event_sink.h"
#include "bucket_sync/extension/diagnostics.h"

#include <variant>

namespace bucket_sync
{

// Existing diagnostics remains the async log/last-error implementation; this
// adapter lets new event producers target the unified port without coupling
// them to the extension's log backend.
class DiagnosticsEventSink final : public EventSink
{
public:
    explicit DiagnosticsEventSink(Diagnostics &diagnostics)
        : diagnostics_(diagnostics)
    {
    }

    void Publish(const Event &event) override
    {
        const auto *log = std::get_if<LogEvent>(&event);
        if (log == nullptr)
            return;
        if (log->level == EventLevel::Error)
            diagnostics_.Error(log->message);
        else
            diagnostics_.Info(log->message);
    }

private:
    Diagnostics &diagnostics_;
};

} // namespace bucket_sync
