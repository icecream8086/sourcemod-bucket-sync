#include "retry.h"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <string>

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

bool IsUnrecoverableError(const Error &error)
{
    switch (error.kind)
    {
    case ErrorKind::NotFound:
    case ErrorKind::Permission:
    case ErrorKind::InvalidArgument:
    case ErrorKind::Conflict:
    case ErrorKind::Cancelled:
        return true;
    case ErrorKind::Timeout:
    case ErrorKind::RateLimited:
    case ErrorKind::Io:
    case ErrorKind::Internal:
        return false;
    case ErrorKind::Other:
        return IsUnrecoverableError(std::string_view(error.message));
    }
    return false;
}

void SleepUnlessCancelled(const CancellationToken &token, std::uint64_t ms,
                          const Clock &clock)
{
    const auto deadline = clock.Now() + std::chrono::milliseconds(ms);
    while (!token.IsCancelled())
    {
        const auto now = clock.Now();
        if (now >= deadline)
            break;
        const auto left = std::chrono::duration_cast<std::chrono::milliseconds>(
            deadline - now);
        if (left.count() <= 0)
            break;
        clock.SleepFor(std::min(left, std::chrono::milliseconds(50)));
    }
}

} // namespace bucket_sync
