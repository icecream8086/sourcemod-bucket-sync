#pragma once

#include <cstdio>
#include <exception>
#include <functional>
#include <string>
#include <string_view>

namespace bucket_sync
{

using ExceptionHandler = std::function<void(std::string_view)>;

// Last-resort exception boundary for worker-thread entry points. Exceptions
// must never escape a std::jthread entry (that calls std::terminate). The
// handler should record the failure, request cancellation, and wake waiters;
// failures inside the handler itself are swallowed so it can never terminate.
[[nodiscard]] inline std::string DescribeCurrentException() noexcept
{
    try
    {
        if (const std::exception_ptr current = std::current_exception())
        {
            try
            {
                std::rethrow_exception(current);
            }
            catch (const std::exception &ex)
            {
                return std::string(ex.what());
            }
            catch (...)
            {
                return "unknown exception";
            }
        }
    }
    catch (...)
    {
    }
    return "unknown exception";
}

inline void RunGuarded(std::string_view context, const std::function<void()> &body,
                       const ExceptionHandler &handler = {}) noexcept
{
    try
    {
        body();
    }
    catch (const std::exception &ex)
    {
        try
        {
            const std::string message =
                std::string(context) + ": " + ex.what();
            if (handler)
                handler(message);
            else
                std::fprintf(stderr, "bucket_sync: uncaught %s\n", message.c_str());
        }
        catch (...)
        {
        }
    }
    catch (...)
    {
        try
        {
            const std::string message =
                std::string(context) + ": unknown exception";
            if (handler)
                handler(message);
            else
                std::fprintf(stderr, "bucket_sync: uncaught %s\n", message.c_str());
        }
        catch (...)
        {
        }
    }
}

} // namespace bucket_sync
