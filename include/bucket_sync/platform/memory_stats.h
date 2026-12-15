#pragma once

#include "bucket_sync/result.h"
#include "bucket_sync/memory.h"

#include <cstdint>
#include <optional>

namespace bucket_sync::platform
{

// Cross-platform resident-set query; callers can still use Linux-only VM size
// details when available. Returns bytes so callers own unit conversion.
[[nodiscard]] Result<std::uint64_t> ResidentSetSizeBytes();
[[nodiscard]] std::optional<MemoryStats> ReadMemoryStats();

} // namespace bucket_sync::platform
