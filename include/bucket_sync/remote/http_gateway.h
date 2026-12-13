#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/config.h"
#include "bucket_sync/http.h"
#include "bucket_sync/result.h"

#include <functional>
#include <string>
#include <string_view>
#include <vector>

namespace bucket_sync
{

// HTTP conversation shared by remote providers: Steam headers, API-key
// boundary, proxy failover and gamemaps requests. It never parses a provider
// payload or builds a fetch plan.
class HttpGateway
{
public:
    using LogFn = std::function<void(std::string_view)>;

    HttpGateway(HttpTransport &http, RemoteConfig options, LogFn logger);

    [[nodiscard]] HttpTransport *Transport() { return &http_; }
    [[nodiscard]] const RemoteConfig &Options() const { return options_; }
    [[nodiscard]] bool HasSteamApiKey() const;
    [[nodiscard]] bool HasGamemapsCredentials() const;

    [[nodiscard]] Result<HttpResponse> Send(HttpRequest request,
                                            const CancellationToken &token,
                                            std::string_view what);
    [[nodiscard]] Result<HttpResponse> SendSensitive(
        HttpRequest request, const CancellationToken &token,
        std::string_view what);
    [[nodiscard]] Result<HttpResponse> PostSteamForm(
        std::string_view path, const std::string &body,
        const CancellationToken &token, std::string_view what);
    [[nodiscard]] Result<HttpResponse> GetSteamQuery(
        std::string_view path, std::string query,
        const CancellationToken &token, std::string_view what);

private:
    void Log(std::string_view message) const;
    [[nodiscard]] std::vector<HttpHeader> SteamHeaders() const;
    void AppendSteamKey(std::string &body) const;

    HttpTransport &http_;
    RemoteConfig options_;
    LogFn logger_;
    std::vector<std::string> steam_bases_;
    std::size_t steam_endpoint_ = 0;
    unsigned steam_failures_ = 0;
};

} // namespace bucket_sync
