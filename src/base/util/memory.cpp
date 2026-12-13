#include "bucket_sync/memory.h"

#include <cstdio>
#include <fstream>
#include <string_view>

#if defined(__GLIBC__)
#include <malloc.h>
#endif

namespace bucket_sync
{

std::optional<MemoryStats> ReadMemoryStats()
{
    std::ifstream in("/proc/self/status");
    if (!in)
        return std::nullopt;

    MemoryStats stats;
    bool have_size = false;
    bool have_rss = false;
    std::string line;
    while (std::getline(in, line))
    {
        const std::string_view view(line);
        const auto parse = [&](std::string_view name, std::uint64_t &out) {
            if (view.rfind(name, 0) != 0)
                return;
            const auto colon = view.find(':');
            if (colon == std::string_view::npos)
                return;
            std::size_t i = colon + 1;
            while (i < view.size() && view[i] == ' ')
                ++i;
            std::uint64_t value = 0;
            bool any = false;
            while (i < view.size() && view[i] >= '0' && view[i] <= '9')
            {
                any = true;
                value = value * 10 + static_cast<unsigned>(view[i] - '0');
                ++i;
            }
            if (any)
            {
                out = value;
                if (name == "VmSize:")
                    have_size = true;
                else
                    have_rss = true;
            }
        };
        parse("VmSize:", stats.vm_size_kb);
        parse("VmRSS:", stats.vm_rss_kb);
    }
    if (!have_size || !have_rss)
        return std::nullopt;
    return stats;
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
