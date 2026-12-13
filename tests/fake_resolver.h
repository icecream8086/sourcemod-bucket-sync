#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/remote.h"

#include <functional>
#include <utility>
#include <vector>

// Resolver stub for downloader tests: the network layer is tested separately.
class FakeRemoteResolver final : public bucket_sync::RemoteResolver
{
public:
    std::function<bucket_sync::Result<bucket_sync::FetchPlan>(
        const bucket_sync::RemoteUrl &, const bucket_sync::CancellationToken &)>
        handler;
    std::vector<bucket_sync::RemoteUrl> requests;
    // Transport used by the downloader for HttpByteSource range reads.
    bucket_sync::HttpTransport *transport = nullptr;

    [[nodiscard]] bucket_sync::Result<bucket_sync::FetchPlan>
    Resolve(const bucket_sync::RemoteUrl &url,
            const bucket_sync::CancellationToken &token) override
    {
        requests.push_back(url);
        if (handler)
            return handler(url, token);
        return bucket_sync::Fail("unexpected resolve: " + url.value);
    }

    [[nodiscard]] bucket_sync::HttpTransport *Transport() override
    {
        return transport;
    }
};
