#include "bucket_sync/memory.h"

#include "bucket_sync/platform/memory_stats.h"

#include <cstdio>
#include <string_view>

#if defined(__GLIBC__)
#include <malloc.h>
#endif

namespace bucket_sync
{

std::optional<MemoryStats> ReadMemoryStats()
{
    return platform::ReadMemoryStats();
}

void TrimAllocator()
{
#if defined(__GLIBC__)
    (void)malloc_trim(0);
#endif
}

std::string FormatMemory(const std::optional<MemoryStats> &stats)
{
    if (!stats)
        return "n/a";
    char buffer[96];
    std::snprintf(buffer, sizeof(buffer), "vm=%lluMB rss=%lluMB",
                  static_cast<unsigned long long>(stats->vm_size_kb / 1024),
                  static_cast<unsigned long long>(stats->vm_rss_kb / 1024));
    return buffer;
}

} // namespace bucket_sync
