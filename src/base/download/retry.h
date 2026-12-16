#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/clock.h"
#include "bucket_sync/result.h"

#include <cstdint>
#include <string_view>

namespace bucket_sync
{

// Permanent errors must not be retried even in forced/unlimited mode.
[[nodiscard]] bool IsUnrecoverableError(std::string_view error);

// Structured errors are classified by ErrorKind first; only ErrorKind::Other
// falls back to the legacy text vocabulary for adapters not migrated yet.
[[nodiscard]] bool IsUnrecoverableError(const Error &error);

// Cancellation-aware sleep used by retry/backoff loops.
void SleepUnlessCancelled(const CancellationToken &token, std::uint64_t ms,
                          const Clock &clock = SystemClockRef());

} // namespace bucket_sync
