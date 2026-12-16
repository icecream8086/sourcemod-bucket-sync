#pragma once

#include "bucket_sync/http.h"
#include "bucket_sync/result.h"

#include <json.hpp>

#include <charconv>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>

namespace bucket_sync
{

using Json = nlohmann::json;

[[nodiscard]] inline const Json *JsonField(const Json &object,
                                           std::string_view key)
{
    if (!object.is_object())
        return nullptr;
    const auto it = object.find(std::string(key));
    if (it == object.end())
        return nullptr;
    return &*it;
}

[[nodiscard]] inline std::optional<std::string> JsonString(const Json &value)
{
    if (!value.is_string())
        return std::nullopt;
    return value.get<std::string>();
}

[[nodiscard]] inline std::optional<std::uint64_t> ParseUintDigits(
    std::string_view text)
{
    if (text.empty())
        return std::nullopt;
    std::uint64_t value = 0;
    const auto *first = text.data();
    const auto *last = first + text.size();
    const auto result = std::from_chars(first, last, value);
    if (result.ec != std::errc{} || result.ptr != last)
        return std::nullopt;
    return value;
}

// Accepts the numeric and the string spelling Steam uses across endpoints.
[[nodiscard]] inline std::optional<std::uint64_t> JsonUint(const Json &value)
{
    if (value.is_number_unsigned())
        return value.get<std::uint64_t>();
    if (value.is_number_integer())
    {
        const std::int64_t signed_value = value.get<std::int64_t>();
        if (signed_value < 0)
            return std::nullopt;
        return static_cast<std::uint64_t>(signed_value);
    }
    if (value.is_string())
        return ParseUintDigits(value.get<std::string>());
    return std::nullopt;
}

[[nodiscard]] inline Result<Json> ParseJsonBody(const HttpResponse &response,
                                                std::string_view what)
{
    Json parsed = Json::parse(response.body.begin(), response.body.end(),
                              nullptr, false);
    if (parsed.is_discarded())
        return Fail(std::string(what) + ": invalid JSON response");
    return parsed;
}

} // namespace bucket_sync
