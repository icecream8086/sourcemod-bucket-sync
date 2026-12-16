#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/download/job.h"
#include "bucket_sync/result.h"

#include <cstddef>
#include <functional>
#include <span>

namespace bucket_sync
{

// One sequential read: 0 means EOF, an error aborts the job. The concrete
// reader decides whether bytes come from an OpenDAL ByteStream or a range
// source; retry/progress/cancel policy lives in one place.
using SequentialRead =
    std::function<Result<std::size_t>(std::span<std::byte> out)>;

// Pulls bytes until EOF, stops on cancellation, and hands every chunk to the
// sink. The sink owns hashing/progress/extraction. Finish() is not called here.
[[nodiscard]] Result<void> SequentialCopy(const SequentialRead &read,
                                          ByteSink &sink,
                                          const CancellationToken &token,
                                          std::span<std::byte> buffer);

} // namespace bucket_sync
