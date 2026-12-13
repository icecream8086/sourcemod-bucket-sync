#include "bucket_sync/remote/steam_details.h"

#include <algorithm>
#include <utility>

namespace bucket_sync
{
namespace
{

constexpr std::size_t kSteamDetailsChunk = 100;
constexpr std::string_view kSteamDetailsServicePath =
    "/IPublishedFileService/GetDetails/v1/";

} // namespace

SteamDetailsProvider::SteamDetailsProvider(HttpGateway &gateway,
                                           const RemoteConfig &options,
                                           LogFn logger)
    : gateway_(gateway), options_(options), logger_(std::move(logger))
{
}

void SteamDetailsProvider::Log(std::string_view message) const
{
    if (logger_)
        logger_(message);
}

Result<std::map<std::uint64_t, Json>>
SteamDetailsProvider::Fetch(const std::vector<std::uint64_t> &ids,
                            const CancellationToken &token)
{
    if (options_.steam.details_api ==
        SteamDetailsApi::SteamWorkshopDownloader)
        return FetchSwd(ids, token);

    auto primary = FetchPublished(ids, token);
    if (primary || !options_.steam.degraded_swd)
        return primary;

    Log("steam details degraded fallback: " + primary.error().message);
    return FetchSwd(ids, token);
}

Result<std::map<std::uint64_t, Json>>
SteamDetailsProvider::FetchSwd(const std::vector<std::uint64_t> &ids,
                               const CancellationToken &token)
{
    constexpr std::size_t kSwdBatch = 50;
    std::map<std::uint64_t, Json> result;
    for (std::size_t offset = 0; offset < ids.size(); offset += kSwdBatch)
    {
        if (token.IsCancelled())
            return Fail("cancelled");
        const std::size_t count = std::min(kSwdBatch, ids.size() - offset);
        Json payload = Json::array();
        for (std::size_t index = 0; index < count; ++index)
            payload.push_back(ids[offset + index]);

        HttpRequest request;
        request.method = "POST";
        request.url = options_.steam.swd_endpoint;
        request.headers = {
            HttpHeader{"Content-Type", "application/json"},
            HttpHeader{"Accept", "application/json"},
            HttpHeader{"Origin", "https://steamworkshopdownloader.io"},
            HttpHeader{"Referer", "https://steamworkshopdownloader.io/"},
        };
        if (!options_.user_agent.empty())
            request.headers.push_back(
                HttpHeader{"User-Agent", options_.user_agent});
        request.body = payload.dump();
        request.timeout_ms = 30000;
        const auto response =
            gateway_.Send(std::move(request), token, "Steam SWD details");
        if (!response)
            return Fail(response.error().message);
        const Result<Json> parsed =
            ParseJsonBody(*response, "Steam SWD details");
        if (!parsed)
            return Fail(parsed.error().message);
        if (!parsed->is_array())
            return Fail("Steam SWD details: expected a JSON array");
        for (const Json &candidate : *parsed)
        {
            const Json *id_field = JsonField(candidate, "publishedfileid");
            const auto id = id_field ? JsonUint(*id_field) : std::nullopt;
            if (id && *id != 0)
                result[*id] = candidate;
        }
    }
    return result;
}

Result<std::map<std::uint64_t, Json>>
SteamDetailsProvider::FetchPublished(const std::vector<std::uint64_t> &ids,
                                     const CancellationToken &token)
{
    std::map<std::uint64_t, Json> result;
    for (std::size_t offset = 0; offset < ids.size();
         offset += kSteamDetailsChunk)
    {
        if (token.IsCancelled())
            return Fail("cancelled");
        const std::size_t count =
            std::min(kSteamDetailsChunk, ids.size() - offset);
        std::string query =
            "includechildren=true&includetags=false&"
            "includeadditionalpreviews=false&includekvtags=false&"
            "includevotes=false&short_description=false&"
            "includeforsaledata=false&includemetadata=false";
        for (std::size_t index = 0; index < count; ++index)
        {
            query += "&publishedfileids%5B";
            query += std::to_string(index);
            query += "%5D=";
            query += std::to_string(ids[offset + index]);
        }
        const auto response = gateway_.GetSteamQuery(
            kSteamDetailsServicePath, std::move(query), token,
            "Steam GetDetails");
        if (!response)
            return Fail(response.error().message);
        const Result<Json> parsed =
            ParseJsonBody(*response, "Steam GetDetails");
        if (!parsed)
            return Fail(parsed.error().message);
        const Json *response_object = JsonField(*parsed, "response");
        if (response_object == nullptr)
            return Fail("Steam GetDetails: missing response");
        const Json *details =
            JsonField(*response_object, "publishedfiledetails");
        if (details == nullptr || !details->is_array())
            return Fail("Steam GetDetails: missing publishedfiledetails array");
        for (const Json &candidate : *details)
        {
            const Json *id_field = JsonField(candidate, "publishedfileid");
            const auto id = id_field ? JsonUint(*id_field) : std::nullopt;
            if (id && *id != 0)
                result[*id] = candidate;
        }
    }
    return result;
}

} // namespace bucket_sync
