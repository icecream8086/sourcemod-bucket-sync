#pragma once

#include <tl/expected.hpp>

#include <cstdint>
#include <string>
#include <utility>

namespace bucket_sync
{

struct Error
{
    std::string message;
    int line = 0;
    int column = 0;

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
    return tl::make_unexpected(Error{std::move(message), line, column});
}

} // namespace bucket_sync
