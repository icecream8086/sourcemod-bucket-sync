#pragma once

#include "bucket_sync/config.h"
#include "bucket_sync/progress.h"

#include <cstddef>
#include <string_view>

namespace bucket_sync
{

// Read-only formatting for native status queries. It never mutates config or
// progress; the extension supplies a snapshot.
class StatusView
{
public:
    static void RenderStatus(const ProgressSnapshot &snapshot,
                             std::string_view current_key, char *buffer,
                             std::size_t maxlen);

    // Current-file line, deliberately separate so the plugin can print it on
    // its own console line instead of gluing two bars together.
    static void RenderCurrentStatus(const ProgressSnapshot &snapshot,
                                    std::string_view current_key, char *buffer,
                                    std::size_t maxlen);

    // Returns 1 when the entry exists, 0 when it is unavailable.
    static int RenderFileStatus(const SyncConfig &config, int index,
                                char *buffer, std::size_t maxlen);
};

} // namespace bucket_sync
