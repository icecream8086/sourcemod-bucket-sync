#pragma once

#include "bucket_sync/async.h"

#include <cstdint>
#include <string_view>

namespace bucket_sync
{

// Permanent errors must not be retried even in forced/unlimited mode.
[[nodiscard]] bool IsUnrecoverableError(std::string_view error);

// Cancellation-aware sleep used by retry/backoff loops.
void SleepUnlessCancelled(const CancellationToken &token, std::uint64_t ms);

} // namespace bucket_sync
