#include "bucket_sync/download/retry.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <string>
#include <thread>

namespace bucket_sync
{

bool IsUnrecoverableError(std::string_view error)
{
    std::string text(error);
    std::transform(text.begin(), text.end(), text.begin(),
                   [](unsigned char c) {
                       return static_cast<char>(std::tolower(c));
                   });
    static constexpr std::string_view needles[] = {
        "not found",     "404",          "nosuchkey",     "no such key",
        "forbidden",     "403",          "permission",    "access denied",
        "invalid argument", "416",       "without content-range",
    };
    for (const std::string_view needle : needles)
    {
        if (text.find(needle) != std::string::npos)
            return true;
    }
    return false;
}

void SleepUnlessCancelled(const CancellationToken &token, std::uint64_t ms)
{
    const auto deadline =
        std::chrono::steady_clock::now() + std::chrono::milliseconds(ms);
    while (!token.IsCancelled())
    {
        const auto now = std::chrono::steady_clock::now();
        if (now >= deadline)
            break;
        const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(
            deadline - now);
        std::this_thread::sleep_for(
            std::min(left, std::chrono::milliseconds(50)));
    }
}

} // namespace bucket_sync
