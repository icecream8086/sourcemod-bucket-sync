#pragma once

#include <cstdint>
#include <optional>
#include <string>

namespace bucket_sync
{

struct MemoryStats
{
    std::uint64_t vm_size_kb = 0;
    std::uint64_t vm_rss_kb = 0;
};

// Best-effort /proc/self/status reader; nullopt outside Linux or on failure.
[[nodiscard]] std::optional<MemoryStats> ReadMemoryStats();

// Returns freed heap pages to the OS when the libc supports it (glibc).
// No-op elsewhere. Call only from a worker, never from a game callback.
void TrimAllocator();

[[nodiscard]] std::string FormatMemory(const std::optional<MemoryStats> &stats);

} // namespace bucket_sync
