#pragma once

#include <tl/expected.hpp>

#include <cstdint>
#include <string>
#include <utility>

namespace bucket_sync
{

enum class ErrorKind : std::uint8_t
{
    Other,
    InvalidArgument,
    NotFound,
    Conflict,
    Permission,
    Timeout,
    Cancelled,
    Io,
    Internal,
    RateLimited,
};

struct Error
{
    std::string message;
    int line = 0;
    int column = 0;
    ErrorKind kind = ErrorKind::Other;

    [[nodiscard]] std::string Format() const
    {
        if (line > 0)
            return message + " (line " + std::to_string(line) + ", column " +
                   std::to_string(column) + ")";
        return message;
    }
};

// New code should return Result<T> instead of bool + out-parameter strings.
// tl::expected is a vendored C++11 header (CC0), avoids std::expected (C++23).
template <typename T>
using Result = tl::expected<T, Error>;

[[nodiscard]] inline tl::unexpected<Error> Fail(std::string message, int line = 0,
                                                int column = 0)
{
    return tl::make_unexpected(
        Error{std::move(message), line, column, ErrorKind::Other});
}

[[nodiscard]] inline tl::unexpected<Error> Fail(Error error)
{
    return tl::make_unexpected(std::move(error));
}

[[nodiscard]] inline tl::unexpected<Error> Fail(ErrorKind kind,
                                                std::string message,
                                                int line = 0, int column = 0)
{
    return tl::make_unexpected(
        Error{std::move(message), line, column, kind});
}

} // namespace bucket_sync
