#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/byte_source.h"
#include "bucket_sync/config.h"
#include "bucket_sync/http.h"
#include "bucket_sync/result.h"
#include "bucket_sync/source.h"

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

namespace bucket_sync
{

// One concrete download: an item file (Steam) or a resolved archive
// (gamemaps). `filename` is already a safe single path component.
struct FetchPart
{
    std::string url;
    std::string filename;
    // Stable source identity used by state/resume (workshop id, gamemaps id).
    // The CDN url may be signed and change between resolves; it must not be
    // the state identity for Steam.
    std::string identity;
    std::uint64_t size = 0;
    bool size_known = false;
    // Extra request headers (cookies/referer) needed for this part.
    std::vector<HttpHeader> headers;
};

struct FetchPlan
{
    std::string name; // item title / gamemaps slug, for logs
    std::vector<FetchPart> parts;
};

// URL identities understood by the resolver.
[[nodiscard]] std::optional<std::uint64_t>
ParseSteamWorkshopId(std::string_view url);
[[nodiscard]] std::optional<std::string> ParseGamemapsId(std::string_view url);

// Collapses a remote filename to one safe path component. Never returns an
// empty string, ".", "..", or a name containing a separator.
[[nodiscard]] std::string SanitizeRemoteFilename(std::string_view raw,
                                                 std::string_view fallback);

// Resolves a configured URL into a concrete fetch plan. Implementations are
// network-facing and run on the sync worker, never on the game thread.
class RemoteResolver
{
public:
    virtual ~RemoteResolver() = default;
    [[nodiscard]] virtual Result<FetchPlan>
    Resolve(const RemoteUrl &url, const CancellationToken &token) = 0;

    // Transport used to build HttpByteSource for the planned parts. Resolvers
    // that do not download return nullptr; the downloader then reports that
    // the source cannot be fetched instead of silently skipping it.
    [[nodiscard]] virtual HttpTransport *Transport() { return nullptr; }
};

// Always returns a resolver; when libcurl is unavailable it reports the build
// limitation instead of failing to construct.
[[nodiscard]] std::unique_ptr<RemoteResolver>
MakeRemoteResolver(HttpTransport &http, RemoteConfig options,
                   std::function<void(std::string_view)> logger = {});

// ByteSource over HTTP range requests. The transport must outlive the source.
class HttpByteSource final : public ByteSource
{
public:
    HttpByteSource(HttpTransport &http, FetchPart part)
        : http_(http), part_(std::move(part))
    {
    }

    [[nodiscard]] std::string_view Name() const override { return part_.url; }

    [[nodiscard]] std::string Identity() const override
    {
        return part_.identity.empty() ? std::string(part_.url)
                                      : part_.identity;
    }

    [[nodiscard]] Result<std::uint64_t> Size() override
    {
        if (part_.size_known)
            return part_.size;
        if (const auto cached = CachedSize())
            return *cached;

        HttpRequest head;
        head.method = "HEAD";
        head.url = part_.url;
        head.headers = part_.headers;
        head.timeout_ms = 30000;
        Result<HttpResponse> response = http_.Perform(head);
        if (response)
        {
            // Many CDNs answer HEAD with 403/404 while Range GET works
            // (Steam's CDN does exactly that), so any HEAD failure falls
            // through to the range probe below.
            if (IsHttpSuccess(response->status))
            {
                if (const auto length = HttpHeaderValue(*response, "content-length"))
                {
                    if (const auto parsed = ParseHttpUint(*length))
                    {
                        CacheSize(*parsed);
                        return *parsed;
                    }
                }
            }
        }

        // HEAD is not universally supported; a one-byte range probe exposes
        // Total in Content-Range even when the server rejects HEAD.
        HttpRequest probe;
        probe.url = part_.url;
        probe.headers = part_.headers;
        probe.headers.push_back(HttpHeader{"Range", "bytes=0-0"});
        probe.headers.push_back(HttpHeader{"Accept-Encoding", "identity"});
        probe.timeout_ms = 30000;
        response = http_.Perform(probe);
        if (!response)
            return tl::make_unexpected(response.error());
        if (response->status == 206)
        {
            if (const auto range = HttpHeaderValue(*response, "content-range"))
            {
                if (const auto total = ContentRangeTotal(*range))
                {
                    CacheSize(*total);
                    return *total;
                }
            }
            // A 206 without Content-Range tells us the probe body length, not
            // the object size; accepting Content-Length here would cache 1 byte.
            return Fail(ErrorKind::InvalidArgument,
                        "http 206 without Content-Range for " + part_.url);
        }
        if (response->status == 200)
        {
            if (const auto length = HttpHeaderValue(*response, "content-length"))
            {
                if (const auto parsed = ParseHttpUint(*length))
                {
                    CacheSize(*parsed);
                    return *parsed;
                }
            }
        }
        const long status = response->status;
        const ErrorKind kind =
            status == 404   ? ErrorKind::NotFound
            : status == 401 || status == 403 ? ErrorKind::Permission
            : status == 416 || (status >= 400 && status < 500 &&
                                status != 408 && status != 429)
                ? ErrorKind::InvalidArgument
            : status == 429 ? ErrorKind::RateLimited
            : status == 408 ? ErrorKind::Timeout
                            : ErrorKind::Other;
        return Fail(kind, "cannot determine remote size for " + part_.url);
    }

    [[nodiscard]] Result<void> ReadRange(std::uint64_t offset,
                                         std::span<std::byte> out) override
    {
        if (out.empty())
            return {};

        HttpRequest request;
        request.url = part_.url;
        request.headers = part_.headers;
        request.headers.push_back(HttpHeader{
            "Range", "bytes=" + std::to_string(offset) + "-" +
                         std::to_string(offset + out.size() - 1)});
        request.headers.push_back(HttpHeader{"Accept-Encoding", "identity"});
        request.timeout_ms = 120000;
        Result<HttpResponse> response = http_.Perform(request);
        if (!response)
            return tl::make_unexpected(response.error());

        if (response->status == 206)
        {
            if (response->body.size() < out.size())
                return Fail(ErrorKind::Io,
                            "http short range body for " + part_.url);
            std::transform(response->body.begin(),
                           response->body.begin() +
                               static_cast<std::ptrdiff_t>(out.size()),
                           out.begin(), [](char c) {
                               return static_cast<std::byte>(
                                   static_cast<unsigned char>(c));
                           });
            if (!CachedSize())
            {
                if (const auto range =
                        HttpHeaderValue(*response, "content-range"))
                {
                    if (const auto total = ContentRangeTotal(*range))
                        CacheSize(*total);
                }
            }
            return {};
        }

        // Some hosts answer a Range request with the whole entity. That is
        // only usable for the first chunk.
        if (response->status == 200)
        {
            if (offset != 0)
                return Fail(ErrorKind::InvalidArgument,
                            "http server ignored Range for " + part_.url);
            if (response->body.size() < out.size())
                return Fail(ErrorKind::Io,
                            "http short body for " + part_.url);
            std::transform(response->body.begin(),
                           response->body.begin() +
                               static_cast<std::ptrdiff_t>(out.size()),
                           out.begin(), [](char c) {
                               return static_cast<std::byte>(
                                   static_cast<unsigned char>(c));
                           });
            if (!CachedSize())
            {
                if (const auto length =
                        HttpHeaderValue(*response, "content-length"))
                {
                    if (const auto parsed = ParseHttpUint(*length))
                        CacheSize(*parsed);
                }
            }
            return {};
        }

        if (response->status == 416)
        {
            // A short object (reported size too large) must fail, never be
            // treated as EOF with the caller's buffer left untouched.
            return Fail(ErrorKind::InvalidArgument,
                        "http 416 for " + part_.url);
        }

        const ErrorKind status_kind =
            response->status == 404  ? ErrorKind::NotFound
            : response->status == 401 || response->status == 403
                ? ErrorKind::Permission
            : response->status == 408 ? ErrorKind::Timeout
            : response->status == 429 ? ErrorKind::RateLimited
            : response->status >= 400 && response->status < 500
                ? ErrorKind::InvalidArgument
                : ErrorKind::Other;
        return Fail(status_kind,
                    "http " + std::to_string(response->status) + " for " +
                        part_.url);
    }

private:
    [[nodiscard]] static std::optional<std::uint64_t>
    ParseHttpUint(std::string_view text)
    {
        std::uint64_t value = 0;
        if (text.empty())
            return std::nullopt;
        for (const char c : text)
        {
            if (c < '0' || c > '9')
                return std::nullopt;
            const std::uint64_t digit = static_cast<std::uint64_t>(c - '0');
            if (value > (UINT64_MAX - digit) / 10)
                return std::nullopt;
            value = value * 10 + digit;
        }
        return value;
    }

    // "bytes 0-0/1234" -> 1234
    [[nodiscard]] static std::optional<std::uint64_t>
    ContentRangeTotal(std::string_view value)
    {
        const std::size_t slash = value.find('/');
        if (slash == std::string_view::npos)
            return std::nullopt;
        const std::string_view total = value.substr(slash + 1);
        if (total.empty() || total == "*")
            return std::nullopt;
        return ParseHttpUint(total);
    }

    [[nodiscard]] std::optional<std::uint64_t> CachedSize() const
    {
        std::lock_guard lock(size_mutex_);
        return size_;
    }

    void CacheSize(std::uint64_t value)
    {
        std::lock_guard lock(size_mutex_);
        size_ = value;
    }

    HttpTransport &http_;
    FetchPart part_;
    mutable std::mutex size_mutex_;
    std::optional<std::uint64_t> size_;
};

// ------------------------------------------------------------------ helpers

[[nodiscard]] inline std::string
SanitizeRemoteFilename(std::string_view raw, std::string_view fallback)
{
    auto clean = [](std::string_view input) {
        std::string name(input);
        // Keep the last component even if the caller passed a path or URL.
        const std::size_t slash = name.find_last_of("/\\");
        if (slash != std::string::npos)
            name.erase(0, slash + 1);
        if (const std::size_t query = name.find_first_of("?#");
            query != std::string::npos)
            name.erase(query);

        std::string safe;
        safe.reserve(name.size());
        for (const char c : name)
        {
            const unsigned char uc = static_cast<unsigned char>(c);
            const bool allowed =
                (uc >= 'a' && uc <= 'z') || (uc >= 'A' && uc <= 'Z') ||
                (uc >= '0' && uc <= '9') || c == '.' || c == '_' ||
                c == '-' || c == '+' || c == '(' || c == ')' || c == '[' ||
                c == ']' || c == ' ';
            safe.push_back(allowed ? c : '_');
        }
        while (!safe.empty() && (safe.front() == '.' || safe.front() == ' '))
            safe.erase(safe.begin());
        while (!safe.empty() && safe.back() == ' ')
            safe.pop_back();
        if (safe == "." || safe == "..")
            safe.clear();
        if (safe.size() > 160)
        {
            std::string extension;
            const std::size_t dot = safe.find_last_of('.');
            if (dot != std::string::npos && dot > 0 &&
                safe.size() - dot <= 16)
                extension = safe.substr(dot);
            safe.resize(160 - extension.size());
            safe += extension;
        }
        return safe;
    };

    std::string safe = clean(raw);
    if (!safe.empty())
        return safe;
    safe = clean(fallback);
    if (!safe.empty())
        return safe;
    return "download.bin";
}

} // namespace bucket_sync
