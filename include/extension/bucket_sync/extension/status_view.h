#pragma once

#include "bucket_sync/extension/status_view_model.h"

#include <cstddef>
#include <string_view>

namespace bucket_sync
{

// Read-only formatting for native status queries. It never mutates config or
// progress; the extension supplies a snapshot.
class StatusView
{
public:
    static void RenderStatus(const StatusViewModel &view, char *buffer,
                             std::size_t maxlen);

    // Current-file line, deliberately separate so the plugin can print it on
    // its own console line instead of gluing two bars together.
    static void RenderCurrentStatus(const StatusViewModel &view, char *buffer,
                                    std::size_t maxlen);

    // Returns 1 when the entry exists, 0 when it is unavailable.
    static int RenderFileStatus(const FileStatusViewModel &view, char *buffer,
                                std::size_t maxlen);
};

} // namespace bucket_sync
