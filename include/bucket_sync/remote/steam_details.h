#pragma once

#include "bucket_sync/async.h"
#include "bucket_sync/config.h"
#include "bucket_sync/remote/http_gateway.h"
#include "bucket_sync/remote/json_support.h"
#include "bucket_sync/result.h"

#include <cstdint>
#include <functional>
#include <map>
#include <string_view>
#include <vector>

namespace bucket_sync
{

// Steam details only: pick Legacy/PublishedFileService/SWD, batch ids and
// return raw detail JSON. It never builds a FetchPlan or walks required items.
class SteamDetailsProvider
{
public:
    using LogFn = std::function<void(std::string_view)>;

    SteamDetailsProvider(HttpGateway &gateway, const RemoteConfig &options,
                         LogFn logger);

    [[nodiscard]] Result<std::map<std::uint64_t, Json>>
    Fetch(const std::vector<std::uint64_t> &ids, const CancellationToken &token);

private:
    [[nodiscard]] Result<std::map<std::uint64_t, Json>>
    FetchSwd(const std::vector<std::uint64_t> &ids,
             const CancellationToken &token);
    [[nodiscard]] Result<std::map<std::uint64_t, Json>>
    FetchPublished(const std::vector<std::uint64_t> &ids,
                   const CancellationToken &token);
    void Log(std::string_view message) const;

    HttpGateway &gateway_;
    const RemoteConfig &options_;
    LogFn logger_;
};

} // namespace bucket_sync
