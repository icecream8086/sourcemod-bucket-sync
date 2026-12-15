#include "bucket_sync/remote/http_gateway.h"

#include <algorithm>
#include <cctype>
#include <string>
#include <utility>
#include <vector>

namespace bucket_sync
{
namespace
{

constexpr std::size_t kErrorSnippetLimit = 160;

std::string LowerAscii(std::string_view text)
{
    std::string out(text);
    std::transform(out.begin(), out.end(), out.begin(),
                   [](unsigned char c) {
                       return static_cast<char>(std::tolower(c));
                   });
    return out;
}

std::string CollapseWhitespace(std::string_view text)
{
    std::string out;
    out.reserve(text.size());
    bool pending_space = false;
    for (const char c : text)
    {
        const bool space = std::isspace(static_cast<unsigned char>(c)) != 0;
        if (space)
        {
            pending_space = !out.empty();
            continue;
        }
        if (pending_space)
        {
            out.push_back(' ');
            pending_space = false;
        }
        out.push_back(c);
    }
    return out;
}

bool IsRetryableStatus(long status) noexcept
{
    return status == 408 || status == 425 || status == 429 ||
           (status >= 500 && status <= 599);
}

void ScrubPermanentNeedles(std::string &text)
{
    static constexpr std::string_view needles[] = {
        "404", "not found", "nosuchkey", "no such key", "403",
        "forbidden", "permission", "access denied", "416"};
    for (const std::string_view needle : needles)
    {
        std::string lower = LowerAscii(text);
        std::size_t at = lower.find(needle);
        while (at != std::string::npos)
        {
            for (std::size_t i = 0; i < needle.size(); ++i)
                text[at + i] = '#';
            at = LowerAscii(text).find(needle, at + needle.size());
        }
    }
}

std::string BodySnippet(std::string_view body, bool retryable)
{
    std::string snippet = CollapseWhitespace(body);
    if (snippet.size() > kErrorSnippetLimit)
    {
        snippet.resize(kErrorSnippetLimit - 3);
        snippet += "...";
    }
    if (retryable)
        ScrubPermanentNeedles(snippet);
    return snippet;
}

Error HttpStatusError(std::string_view what, long status, std::string_view body)
{
    std::string message(what);
    message += ": http ";
    message += std::to_string(status);
    const bool retryable = IsRetryableStatus(status);
    if (retryable)
        message += " (retryable)";
    const std::string snippet = BodySnippet(body, retryable);
    if (!snippet.empty())
    {
        message += ": ";
        message += snippet;
    }
    return Error{std::move(message), 0, 0};
}

std::string JoinUrl(std::string_view base, std::string_view path)
{
    std::string url(base);
    while (!url.empty() && url.back() == '/')
        url.pop_back();
    if (!path.empty() && path.front() != '/')
        url.push_back('/');
    url.append(path);
    return url;
}

bool IsRetryableSteamProxyError(std::string_view error)
{
    const std::string lower = LowerAscii(error);
    if (lower.find("cancelled") != std::string::npos)
        return false;
    if (lower.find("invalid json") != std::string::npos)
        return false;
    if (lower.find("http 429") != std::string::npos)
        return true;
    if (lower.find("http 4") != std::string::npos)
        return false;
    if (lower.find("http 5") != std::string::npos)
        return true;
    if (lower.find("curl:") != std::string::npos)
        return true;
    return true;
}

} // namespace

HttpGateway::HttpGateway(HttpTransport &http, RemoteConfig options, LogFn logger)
    : http_(http), options_(std::move(options)), logger_(std::move(logger))
{
    steam_bases_.push_back(options_.steam.api_base);
    for (const std::string &fallback : options_.steam.api_fallbacks)
    {
        if (!fallback.empty() &&
            std::find(steam_bases_.begin(), steam_bases_.end(), fallback) ==
                steam_bases_.end())
            steam_bases_.push_back(fallback);
    }
}

void HttpGateway::Log(std::string_view message) const
{
    if (logger_)
        logger_(message);
}

bool HttpGateway::HasSteamApiKey() const
{
    return options_.steam.api_key && !options_.steam.api_key->empty();
}

bool HttpGateway::HasGamemapsCredentials() const
{
    return options_.gamemaps.username && !options_.gamemaps.username->empty() &&
           options_.gamemaps.password && !options_.gamemaps.password->empty();
}

Result<HttpResponse> HttpGateway::Send(HttpRequest request,
                                       const CancellationToken &token,
                                       std::string_view what)
{
    if (token.IsCancelled())
        return Fail("cancelled");
    Result<HttpResponse> response = http_.Perform(request);
    if (!response)
        return Fail(std::string(what) + ": " + response.error().message);
    if (!IsHttpSuccess(response->status))
        return tl::make_unexpected(
            HttpStatusError(what, response->status, response->body));
    return response;
}

Result<HttpResponse> HttpGateway::SendSensitive(HttpRequest request,
                                                const CancellationToken &token,
                                                std::string_view what)
{
    if (token.IsCancelled())
        return Fail("cancelled");
    Result<HttpResponse> response = http_.Perform(request);
    if (!response)
        return Fail(std::string(what) + ": " + response.error().message);
    if (!IsHttpSuccess(response->status))
        return Fail(std::string(what) + ": http " +
                    std::to_string(response->status));
    return response;
}

std::vector<HttpHeader> HttpGateway::SteamHeaders() const
{
    std::vector<HttpHeader> headers;
    headers.push_back(
        HttpHeader{"Content-Type", "application/x-www-form-urlencoded"});
    headers.push_back(HttpHeader{"Accept", "application/json"});
    if (!options_.user_agent.empty())
        headers.push_back(HttpHeader{"User-Agent", options_.user_agent});
    return headers;
}

void HttpGateway::AppendSteamKey(std::string &body) const
{
    if (!options_.steam.api_key || options_.steam.api_key->empty())
        return;
    body += "&key=" + FormUrlEncode(*options_.steam.api_key);
}

Result<HttpResponse> HttpGateway::PostSteamForm(std::string_view path,
                                                const std::string &body,
                                                const CancellationToken &token,
                                                std::string_view what)
{
    while (true)
    {
        HttpRequest request;
        request.method = "POST";
        request.url = JoinUrl(steam_bases_[steam_endpoint_], path);
        request.headers = SteamHeaders();
        request.body = body;
        if (steam_endpoint_ == 0)
            AppendSteamKey(request.body);
        request.timeout_ms = 30000;
        Result<HttpResponse> response = Send(std::move(request), token, what);
        if (response)
        {
            steam_failures_ = 0;
            return response;
        }

        const std::string &message = response.error().message;
        if (token.IsCancelled() || !IsRetryableSteamProxyError(message))
            return response;

        ++steam_failures_;
        if (options_.steam.failover_after == 0 ||
            steam_failures_ < options_.steam.failover_after ||
            steam_endpoint_ + 1 >= steam_bases_.size())
            return response;

        const std::string failed = steam_bases_[steam_endpoint_];
        ++steam_endpoint_;
        steam_failures_ = 0;
        Log("steam api failover " + failed + " -> " +
            steam_bases_[steam_endpoint_]);
    }
}

Result<HttpResponse> HttpGateway::GetSteamQuery(std::string_view path,
                                                std::string query,
                                                const CancellationToken &token,
                                                std::string_view what)
{
    while (true)
    {
        HttpRequest request;
        request.method = "GET";
        request.url = JoinUrl(steam_bases_[steam_endpoint_], path);
        request.url += request.url.find('?') == std::string::npos ? "?" : "&";
        request.url += query;
        if (steam_endpoint_ == 0 && options_.steam.api_key &&
            !options_.steam.api_key->empty())
        {
            request.url += "&key=";
            request.url += FormUrlEncode(*options_.steam.api_key);
        }
        request.headers = SteamHeaders();
        request.timeout_ms = 30000;
        Result<HttpResponse> response = Send(std::move(request), token, what);
        if (response)
        {
            steam_failures_ = 0;
            return response;
        }

        const std::string &message = response.error().message;
        if (token.IsCancelled() || !IsRetryableSteamProxyError(message))
            return response;

        ++steam_failures_;
        if (options_.steam.failover_after == 0 ||
            steam_failures_ < options_.steam.failover_after ||
            steam_endpoint_ + 1 >= steam_bases_.size())
            return response;

        const std::string failed = steam_bases_[steam_endpoint_];
        ++steam_endpoint_;
        steam_failures_ = 0;
        Log("steam api failover " + failed + " -> " +
            steam_bases_[steam_endpoint_]);
    }
}

} // namespace bucket_sync
