#pragma once

#include "bucket_sync/http.h"

#include <functional>
#include <mutex>
#include <string>
#include <utility>
#include <vector>

// Scriptable HttpTransport for host tests. Never touches the network.
// Downloader tests hit it from multiple worker threads, so Perform() and the
// request log are mutex-protected; handlers must not call back into Perform().
class FakeHttpTransport final : public bucket_sync::HttpTransport
{
public:
    std::vector<bucket_sync::HttpRequest> requests;
    std::function<bucket_sync::Result<bucket_sync::HttpResponse>(
        const bucket_sync::HttpRequest &)>
        handler;

    [[nodiscard]] bucket_sync::Result<bucket_sync::HttpResponse>
    Perform(const bucket_sync::HttpRequest &request) override
    {
        std::function<bucket_sync::Result<bucket_sync::HttpResponse>(
            const bucket_sync::HttpRequest &)>
            callback;
        {
            std::lock_guard lock(mutex_);
            requests.push_back(request);
            callback = handler;
        }
        if (callback)
            return callback(request);
        return bucket_sync::Fail("unexpected HTTP request: " + request.method +
                                 " " + request.url);
    }

    [[nodiscard]] std::size_t RequestCount() const
    {
        std::lock_guard lock(mutex_);
        return requests.size();
    }

private:
    mutable std::mutex mutex_;
};

inline bucket_sync::HttpResponse
MakeHttpResponse(long status, std::string body,
                 std::vector<bucket_sync::HttpHeader> headers = {},
                 std::string effective_url = {})
{
    bucket_sync::HttpResponse response;
    response.status = status;
    response.body = std::move(body);
    response.headers = std::move(headers);
    response.effective_url = std::move(effective_url);
    return response;
}
