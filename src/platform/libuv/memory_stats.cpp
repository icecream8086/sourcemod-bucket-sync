#include "bucket_sync/platform/memory_stats.h"

#include <uv.h>

#include <cstdint>
#include <fstream>
#include <string>
#include <string_view>

namespace bucket_sync::platform
{

Result<std::uint64_t> ResidentSetSizeBytes()
{
    std::size_t bytes = 0;
    const int result = uv_resident_set_memory(&bytes);
    if (result < 0)
        return Fail(ErrorKind::Io, std::string("resident set memory: ") +
                                      uv_strerror(result));
    return static_cast<std::uint64_t>(bytes);
}

std::optional<MemoryStats> ReadMemoryStats()
{
#if defined(__linux__)
    std::ifstream in("/proc/self/status");
    if (!in)
    {
        const auto rss = ResidentSetSizeBytes();
        if (!rss)
            return std::nullopt;
        MemoryStats stats;
        stats.vm_rss_kb = *rss / 1024;
        return stats;
    }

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
    if (have_size && have_rss)
        return stats;
#endif
    const auto rss = ResidentSetSizeBytes();
    if (!rss)
        return std::nullopt;
    MemoryStats fallback;
    fallback.vm_rss_kb = *rss / 1024;
    return fallback;
}

} // namespace bucket_sync::platform
