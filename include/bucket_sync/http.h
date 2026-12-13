#pragma once

#include "bucket_sync/result.h"

#include <cstdint>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace bucket_sync
{

struct HttpHeader
{
    std::string name;
    std::string value;
};

struct HttpRequest
{
    std::string method = "GET";
    std::string url;
    std::vector<HttpHeader> headers;
    std::string body;
    std::uint64_t connect_timeout_ms = 15000;
    std::uint64_t timeout_ms = 60000;
    bool follow_redirects = true;
};

struct HttpResponse
{
    long status = 0;
    std::vector<HttpHeader> headers;
    std::string body;
    std::string effective_url;
};

// One HTTP conversation. Implementations may keep a cookie jar/connection
// alive across Perform() calls; the resolver relies on that for the optional
// gamemaps login fallback.
class HttpTransport
{
public:
    virtual ~HttpTransport() = default;
    virtual Result<HttpResponse> Perform(const HttpRequest &request) = 0;
};

// Case-insensitive header lookup; the first matching header wins.
[[nodiscard]] inline std::optional<std::string_view>
HttpHeaderValue(const HttpResponse &response, std::string_view name)
{
    auto equals_ci = [](std::string_view a, std::string_view b) {
        if (a.size() != b.size())
            return false;
        for (std::size_t i = 0; i < a.size(); ++i)
        {
            const char ca = a[i] >= 'A' && a[i] <= 'Z'
                                ? static_cast<char>(a[i] - 'A' + 'a')
                                : a[i];
            const char cb = b[i] >= 'A' && b[i] <= 'Z'
                                ? static_cast<char>(b[i] - 'A' + 'a')
                                : b[i];
            if (ca != cb)
                return false;
        }
        return true;
    };
    for (const HttpHeader &header : response.headers)
    {
        if (equals_ci(header.name, name))
            return std::string_view(header.value);
    }
    return std::nullopt;
}

[[nodiscard]] inline bool IsHttpSuccess(long status) noexcept
{
    return status >= 200 && status < 300;
}

// form-urlencoded value (space -> '+', unreserved characters kept).
[[nodiscard]] std::string FormUrlEncode(std::string_view value);

// Returns nullptr and sets error when the build has no libcurl support.
[[nodiscard]] std::unique_ptr<HttpTransport>
MakeCurlHttpTransport(std::string &error);

// libcurl is optional at link time: the factory above is still defined when
// BUCKET_HTTP_ENABLED is off so callers never need #ifdef.
[[nodiscard]] bool HttpTransportAvailable() noexcept;

} // namespace bucket_sync
