#include "bucket_sync/http.h"
#include "bucket_sync/remote.h"

#include "fake_http.h"

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <iostream>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

namespace
{

using namespace bucket_sync;

int g_failures = 0;

void Check(bool condition, std::string_view what)
{
    if (!condition)
    {
        std::cerr << "FAIL: " << what << '\n';
        ++g_failures;
    }
}

void CheckEq(std::string_view actual, std::string_view expected,
             std::string_view what)
{
    if (actual != expected)
    {
        std::cerr << "FAIL: " << what << " (got '" << actual << "', expected '"
                  << expected << "')\n";
        ++g_failures;
    }
}

bool Contains(std::string_view haystack, std::string_view needle)
{
    return haystack.find(needle) != std::string_view::npos;
}

bool HasHeaderValue(const HttpRequest &request, std::string_view name,
                    std::string_view value)
{
    for (const HttpHeader &header : request.headers)
    {
        if (std::string_view(header.name) == name &&
            std::string_view(header.value) == value)
            return true;
    }
    return false;
}

std::unique_ptr<RemoteResolver>
MakeResolver(FakeHttpTransport &http, RemoteConfig options,
             std::vector<std::string> *logs = nullptr)
{
    return MakeRemoteResolver(
        http, std::move(options),
        [logs](std::string_view message) {
            if (logs != nullptr)
                logs->emplace_back(message);
        });
}

// ---------------------------------------------------------- Steam JSON data

std::string EmptyCollectionJson()
{
    return R"({"response":{"result":1,"resultcount":0,"collectiondetails":[]}})";
}

std::string SteamCollectionJson(
    std::uint64_t collection_id,
    const std::vector<std::pair<std::uint64_t, int>> &children)
{
    std::string body =
        R"({"response":{"result":1,"resultcount":1,"collectiondetails":[{"publishedfileid":")" +
        std::to_string(collection_id) + R"(","result":1,"children":[)";
    for (std::size_t i = 0; i < children.size(); ++i)
    {
        if (i != 0)
            body += ',';
        body += R"({"publishedfileid":")" +
                std::to_string(children[i].first) + R"(","sortorder":)" +
                std::to_string(children[i].second) + R"(,"filetype":0})";
    }
    body += "]}]}}";
    return body;
}

std::string SteamFileDetail(std::uint64_t id, std::string_view filename,
                            std::string_view url, std::string_view size,
                            std::string_view title)
{
    return R"({"publishedfileid":")" + std::to_string(id) +
           R"(","result":1,"filename":")" + std::string(filename) +
           R"(","file_url":")" + std::string(url) + R"(","file_size":")" +
           std::string(size) + R"(","title":")" + std::string(title) + R"("})";
}

std::string SteamFileDetailWithChildren(
    std::uint64_t id, std::string_view filename, std::string_view url,
    std::string_view size, std::string_view title, int file_type,
    const std::vector<std::pair<std::uint64_t, int>> &children,
    int result = 1)
{
    std::string body = R"({"publishedfileid":")" + std::to_string(id) +
                       R"(","result":)" + std::to_string(result) +
                       R"(,"file_type":)" + std::to_string(file_type) +
                       R"(,"filename":")" + std::string(filename) +
                       R"(","file_url":")" + std::string(url) +
                       R"(","file_size":")" + std::string(size) +
                       R"(","title":")" + std::string(title) +
                       R"(","children":[)";
    for (std::size_t i = 0; i < children.size(); ++i)
    {
        if (i != 0)
            body += ',';
        body += R"({"publishedfileid":")" +
                std::to_string(children[i].first) + R"(","sortorder":)" +
                std::to_string(children[i].second) + R"(,"file_type":0})";
    }
    body += "]}";
    return body;
}

std::string SteamDetailsJson(const std::vector<std::string> &details)
{
    std::string body = R"({"response":{"result":1,"resultcount":)" +
                       std::to_string(details.size()) +
                       R"(,"publishedfiledetails":[)";
    for (std::size_t i = 0; i < details.size(); ++i)
    {
        if (i != 0)
            body += ',';
        body += details[i];
    }
    body += "]}}";
    return body;
}

// Ids referenced by a GetPublishedFileDetails request body, in order.
std::vector<std::uint64_t> BodyIds(std::string_view body)
{
    static constexpr std::string_view kMarker = "publishedfileids%5B";
    std::vector<std::uint64_t> ids;
    std::size_t cursor = 0;
    while ((cursor = body.find(kMarker, cursor)) != std::string_view::npos)
    {
        cursor += kMarker.size();
        const std::size_t close = body.find("%5D=", cursor);
        if (close == std::string_view::npos)
            break;
        std::size_t end = body.find('&', close + 4);
        if (end == std::string_view::npos)
            end = body.size();
        ids.push_back(static_cast<std::uint64_t>(
            std::stoull(std::string(body.substr(close + 4, end - close - 4)))));
        cursor = end;
    }
    return ids;
}

std::vector<std::uint64_t> PublishedIds(std::string_view url)
{
    static constexpr std::string_view kMarker = "publishedfileids%5B";
    std::vector<std::uint64_t> ids;
    std::size_t cursor = 0;
    while ((cursor = url.find(kMarker, cursor)) != std::string_view::npos)
    {
        cursor += kMarker.size();
        const std::size_t close = url.find("%5D=", cursor);
        if (close == std::string_view::npos)
            break;
        std::size_t end = url.find('&', close + 4);
        if (end == std::string_view::npos)
            end = url.size();
        ids.push_back(static_cast<std::uint64_t>(
            std::stoull(std::string(url.substr(close + 4, end - close - 4)))));
        cursor = end;
    }
    return ids;
}

bool IsDetailsServiceRequest(const HttpRequest &request)
{
    return Contains(request.url, "IPublishedFileService/GetDetails");
}

bool IsCollectionRequest(const HttpRequest &request)
{
    return Contains(request.url, "GetCollectionDetails");
}

bool IsDetailsRequest(const HttpRequest &request)
{
    return Contains(request.url, "GetPublishedFileDetails");
}

Result<HttpResponse> OkBody(std::string body, const HttpRequest &request)
{
    return Result<HttpResponse>(MakeHttpResponse(200, std::move(body), {},
                                                 request.url));
}

RemoteUrl SteamUrl(std::string value)
{
    RemoteUrl url;
    url.value = std::move(value);
    url.kind = RemoteKind::SteamWorkshop;
    return url;
}

RemoteUrl GamemapsUrl(std::string value)
{
    RemoteUrl url;
    url.value = std::move(value);
    url.kind = RemoteKind::Gamemaps;
    return url;
}

// ------------------------------------------------------------- legacy tests

void TestFormEncode()
{
    CheckEq(FormUrlEncode("a b"), "a+b", "form space");
    CheckEq(FormUrlEncode("a+b"), "a%2Bb", "form plus");
    CheckEq(FormUrlEncode("中文"), "%E4%B8%AD%E6%96%87", "form utf8");
    CheckEq(FormUrlEncode("a/b?c=d&e"), "a%2Fb%3Fc%3Dd%26e", "form reserved");
}

void TestSanitize()
{
    CheckEq(SanitizeRemoteFilename("../../etc/passwd", "fallback"),
            "passwd", "traversal basename");
    CheckEq(SanitizeRemoteFilename("file.vpk?x=1", "fallback"), "file.vpk",
            "strip query");
    CheckEq(SanitizeRemoteFilename("..", "fallback"), "fallback",
            "dotdot fallback");
    CheckEq(SanitizeRemoteFilename("", ""), "download.bin", "ultimate fallback");
    CheckEq(SanitizeRemoteFilename(std::string_view("a\0b.vpk", 7), "f"),
            "a_b.vpk", "nul replaced");
    CheckEq(SanitizeRemoteFilename("C:\\maps\\c1m1.vpk", "f"), "c1m1.vpk",
            "windows separators");
}

void TestSteamUrl()
{
    Check(ParseSteamWorkshopId(
              "https://steamcommunity.com/sharedfiles/filedetails/?id=3830961032") ==
              3830961032u,
          "steam sharedfiles id");
    Check(ParseSteamWorkshopId(
              "https://steamcommunity.com/workshop/filedetails/?id=3441604783&x=1") ==
              3441604783u,
          "steam workshop id");
    Check(ParseSteamWorkshopId("steam://url/CommunityFilePage/12345") == 12345u,
          "steam protocol url");
    Check(!ParseSteamWorkshopId("https://steamcommunity.com/sharedfiles/filedetails/?id=abc"),
          "steam non-numeric id");
    Check(!ParseSteamWorkshopId("https://example.com/sharedfiles/filedetails/?id=1"),
          "steam wrong host");
}

void TestGamemapsUrl()
{
    Check(ParseGamemapsId("https://www.gamemaps.com/details/36516") == "36516",
          "gamemaps id");
    Check(ParseGamemapsId("https://gamemaps.com/details/36516-slug") == "36516",
          "gamemaps slug id");
    Check(ParseGamemapsId("https://www.gamemaps.com/details/36516/") == "36516",
          "gamemaps trailing slash");
    Check(!ParseGamemapsId("https://www.gamemaps.com/maps/36516"),
          "gamemaps wrong path");
}

void TestHttpByteSource()
{
    FakeHttpTransport transport;
    FetchPart part;
    part.url = "https://cdn.example.test/file.vpk";
    part.filename = "file.vpk";
    part.identity = "steam:42";

    HttpByteSource identified(transport, part);
    Check(identified.Identity() == "steam:42",
          "stable part identity is not the CDN URL");
    Check(identified.Name() == "https://cdn.example.test/file.vpk",
          "part name remains the transfer URL");

    transport.handler = [](const HttpRequest &request) {
        if (request.method == "HEAD")
        {
            return Result<HttpResponse>(MakeHttpResponse(
                200, "", {HttpHeader{"Content-Length", "16"}}));
        }
        if (request.method == "GET")
        {
            // Range is sent as a header, not as a curl option.
            std::string header;
            for (const HttpHeader &h : request.headers)
                if (h.name == "Range")
                    header = h.value;
            if (header == "bytes=0-3")
                return Result<HttpResponse>(MakeHttpResponse(
                    206, "abcd", {HttpHeader{"Content-Range", "bytes 0-3/16"}}));
            if (header == "bytes=4-7")
                return Result<HttpResponse>(MakeHttpResponse(
                    206, "efgh", {HttpHeader{"Content-Range", "bytes 4-7/16"}}));
            if (header == "bytes=0-0")
                return Result<HttpResponse>(MakeHttpResponse(
                    206, "a", {HttpHeader{"Content-Range", "bytes 0-0/16"}}));
        }
        return Result<HttpResponse>(Fail("unexpected range request"));
    };

    HttpByteSource source(transport, part);
    const auto size = source.Size();
    Check(size && *size == 16, "http size from HEAD");

    std::array<std::byte, 4> buffer{};
    auto read = source.ReadRange(0, buffer);
    Check(read.has_value(), "http range read");
    Check(std::string_view(reinterpret_cast<const char *>(buffer.data()),
                           buffer.size()) == "abcd",
          "http range content");
    read = source.ReadRange(4, buffer);
    Check(read.has_value(), "http second range");
    Check(std::string_view(reinterpret_cast<const char *>(buffer.data()),
                           buffer.size()) == "efgh",
          "http second range content");

    // A server that ignores Range is only usable at offset zero.
    FakeHttpTransport ignoring;
    ignoring.handler = [](const HttpRequest &) {
        return Result<HttpResponse>(MakeHttpResponse(
            200, "abcdefgh", {HttpHeader{"Content-Length", "8"}}));
    };
    FetchPart probe;
    probe.url = "https://cdn.example.test/whole.bin";
    probe.filename = "whole.bin";
    HttpByteSource whole(ignoring, probe);
    read = whole.ReadRange(4, buffer);
    Check(!read.has_value(), "http ignored range at offset");
}

// ------------------------------------------------------------ Steam tests

void TestSteamSingleItem()
{
    FakeHttpTransport http;
    std::vector<std::string> logs;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        if (IsCollectionRequest(request))
            return OkBody(EmptyCollectionJson(), request);
        if (IsDetailsRequest(request))
            return OkBody(
                SteamDetailsJson({SteamFileDetail(
                    3830961032u, "bayanicitynov6.vpk",
                    "https://cdn.steamusercontent.com/ugc/9347115753158455822/"
                    "7BE0FB9392572E8F73CBF7FE3E210EEB48011B87/",
                    "347277551", "Bayani City 5/5")}),
                request);
        return Result<HttpResponse>(Fail("unexpected " + request.url));
    };

    RemoteConfig options;
    const auto resolver = MakeResolver(http, options, &logs);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/"
                 "?id=3830961032"),
        CancellationToken{});
    Check(plan.has_value(), "steam single: resolves");
    if (!plan)
    {
        std::cerr << "  error: " << plan.error().message << '\n';
        return;
    }
    Check(plan->parts.size() == 1, "steam single: one part");
    CheckEq(plan->name, "Bayani City 5/5", "steam single: plan name");
    CheckEq(plan->parts[0].url,
            "https://cdn.steamusercontent.com/ugc/9347115753158455822/"
            "7BE0FB9392572E8F73CBF7FE3E210EEB48011B87/",
            "steam single: part url");
    // file_url ends with '/', so the filename field wins.
    CheckEq(plan->parts[0].filename, "bayanicitynov6.vpk",
            "steam single: part filename");
    Check(plan->parts[0].size_known, "steam single: size known");
    Check(plan->parts[0].size == 347277551u, "steam single: size value");

    Check(http.requests.size() == 2, "steam single: two requests");
    if (http.requests.size() != 2)
        return;
    CheckEq(http.requests[0].method, "POST", "steam collection: method");
    CheckEq(http.requests[0].url,
            "https://api.steampowered.com/ISteamRemoteStorage/"
            "GetCollectionDetails/v1/",
            "steam collection: url");
    CheckEq(http.requests[0].body,
            "collectioncount=1&publishedfileids%5B0%5D=3830961032",
            "steam collection: body");
    CheckEq(http.requests[1].url,
            "https://api.steampowered.com/ISteamRemoteStorage/"
            "GetPublishedFileDetails/v1/",
            "steam details: url");
    CheckEq(http.requests[1].body,
            "itemcount=1&publishedfileids%5B0%5D=3830961032",
            "steam details: body");
    Check(HasHeaderValue(http.requests[0], "Content-Type",
                         "application/x-www-form-urlencoded"),
          "steam collection: form content type");
    Check(HasHeaderValue(http.requests[0], "User-Agent",
                         options.user_agent),
          "steam collection: user agent");
}

void TestSteamCollection()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        if (IsCollectionRequest(request))
            return OkBody(SteamCollectionJson(
                              3441604783u,
                              {{333u, 2}, {111u, 1}, {3441604783u, 0}, {111u, 9}}),
                          request);
        if (IsDetailsRequest(request))
        {
            // Deliberately reversed: the resolver must follow child order.
            std::vector<std::string> details;
            for (const std::uint64_t id : BodyIds(request.body))
                details.push_back(SteamFileDetail(
                    id, std::to_string(id) + ".vpk",
                    "https://cdn.example.test/" + std::to_string(id) + ".vpk",
                    "2048", "item " + std::to_string(id)));
            return OkBody(SteamDetailsJson(details), request);
        }
        return Result<HttpResponse>(Fail("unexpected " + request.url));
    };

    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/"
                 "?id=3441604783"),
        CancellationToken{});
    Check(plan.has_value(), "steam collection: resolves");
    if (!plan)
    {
        std::cerr << "  error: " << plan.error().message << '\n';
        return;
    }
    CheckEq(plan->name, "Steam collection 3441604783 (2 items)",
            "steam collection: plan name");
    Check(plan->parts.size() == 2, "steam collection: two parts");
    if (plan->parts.size() != 2)
        return;
    CheckEq(plan->parts[0].url, "https://cdn.example.test/111.vpk",
            "steam collection: sortorder 1 first");
    CheckEq(plan->parts[1].url, "https://cdn.example.test/333.vpk",
            "steam collection: sortorder 2 second");
    CheckEq(plan->parts[0].filename, "111.vpk", "steam collection: filename");
    CheckEq(plan->parts[1].filename, "333.vpk", "steam collection: filename 2");

    Check(http.requests.size() == 2, "steam collection: two requests");
    if (http.requests.size() != 2)
        return;
    CheckEq(http.requests[1].body,
            "itemcount=2&publishedfileids%5B0%5D=111"
            "&publishedfileids%5B1%5D=333",
            "steam collection: batched details body");
}

void TestSteamMissingResult()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        if (IsCollectionRequest(request))
            return OkBody(EmptyCollectionJson(), request);
        if (IsDetailsRequest(request))
            return OkBody(
                R"({"response":{"result":1,"resultcount":1,"publishedfiledetails":[{"publishedfileid":"555","result":9}]}})",
                request);
        return Result<HttpResponse>(Fail("unexpected " + request.url));
    };
    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=555"),
        CancellationToken{});
    Check(!plan.has_value(), "steam result 9: fails");
    if (!plan)
    {
        Check(Contains(plan.error().message, "not found"),
              "steam result 9: mentions not found");
        Check(Contains(plan.error().message, "555"),
              "steam result 9: mentions item id");
    }
}

void TestSteamNoDownload()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        if (IsCollectionRequest(request))
            return OkBody(EmptyCollectionJson(), request);
        if (IsDetailsRequest(request))
            return OkBody(
                SteamDetailsJson({SteamFileDetail(
                    777u, "", "", "0", "Broken item")}),
                request);
        return Result<HttpResponse>(Fail("unexpected " + request.url));
    };
    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=777"),
        CancellationToken{});
    Check(!plan.has_value(), "steam empty file_url: fails");
    if (!plan)
    {
        Check(Contains(plan.error().message, "no downloadable file"),
              "steam empty file_url: message");
        Check(Contains(plan.error().message, "777"),
              "steam empty file_url: item id");
    }
}

void TestSteamFilenameFallbacks()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        if (IsCollectionRequest(request))
            return OkBody(EmptyCollectionJson(), request);
        if (IsDetailsRequest(request))
        {
            // 1) empty filename, url basename wins; 2) both empty -> <id>.vpk.
            std::vector<std::string> details;
            for (const std::uint64_t id : BodyIds(request.body))
            {
                if (id == 10u)
                    details.push_back(SteamFileDetail(
                        id, "", "https://cdn.example.test/path/map_pack.zip",
                        "512", "A"));
                else
                    details.push_back(SteamFileDetail(
                        id, "", "https://cdn.example.test/path/", "512", "B"));
            }
            return OkBody(SteamDetailsJson(details), request);
        }
        return Result<HttpResponse>(Fail("unexpected " + request.url));
    };
    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=10"),
        CancellationToken{});
    Check(plan.has_value(), "steam filename: resolves");
    if (plan)
        CheckEq(plan->parts[0].filename, "map_pack.zip",
                "steam filename: url basename");

    // Same flow for an item id whose URL basename is empty.
    const auto resolver2 = MakeResolver(http, options);
    const auto plan2 = resolver2->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=11"),
        CancellationToken{});
    Check(plan2.has_value(), "steam filename fallback: resolves");
    if (plan2)
        CheckEq(plan2->parts[0].filename, "11.vpk",
                "steam filename: id fallback");
}

void TestSteamStatusErrors()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        return Result<HttpResponse>(
            MakeHttpResponse(503, "<html>down for maintenance</html>", {},
                             request.url));
    };
    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=42"),
        CancellationToken{});
    Check(!plan.has_value(), "steam 503: fails");
    if (!plan)
    {
        Check(Contains(plan.error().message, "503"), "steam 503: status");
        Check(Contains(plan.error().message, "maintenance"),
              "steam 503: body snippet");
        Check(Contains(plan.error().message, "retryable"),
              "steam 503: retryable marker");
    }

    FakeHttpTransport http404;
    http404.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        return Result<HttpResponse>(
            MakeHttpResponse(404, "not here", {}, request.url));
    };
    const auto resolver404 = MakeResolver(http404, options);
    const auto plan404 = resolver404->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=43"),
        CancellationToken{});
    Check(!plan404.has_value(), "steam 404: fails");
    if (!plan404)
        Check(Contains(plan404.error().message, "404"), "steam 404: status");
}

void TestSteamApiKey()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        if (IsCollectionRequest(request))
            return OkBody(EmptyCollectionJson(), request);
        if (IsDetailsRequest(request))
            return OkBody(SteamDetailsJson({SteamFileDetail(
                              99u, "x.vpk", "https://cdn.example.test/x.vpk",
                              "1", "Keyed")}),
                          request);
        return Result<HttpResponse>(Fail("unexpected " + request.url));
    };
    RemoteConfig options;
    options.steam.api_key = std::string("k3y with space");
    std::vector<std::string> logs;
    const auto resolver = MakeResolver(http, options, &logs);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=99"),
        CancellationToken{});
    Check(plan.has_value(), "steam api key: resolves");
    Check(http.requests.size() == 2, "steam api key: two requests");
    if (http.requests.size() == 2)
    {
        Check(Contains(http.requests[0].body, "key=k3y+with+space"),
              "steam api key: collection body key");
        Check(Contains(http.requests[1].body, "key=k3y+with+space"),
              "steam api key: details body key");
    }
    for (const std::string &line : logs)
    {
        Check(!Contains(line, "k3y"),
              "steam api key: never logged");
        Check(!Contains(line, "with space"),
              "steam api key: secret never logged");
    }
}

void TestSteamAnonymousPolicy()
{
    // remote_anonymous=false without an API key is rejected before any I/O.
    FakeHttpTransport http;
    RemoteConfig options;
    options.anonymous = false;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=7"),
        CancellationToken{});
    Check(!plan.has_value(), "steam anonymous=false: fails without key");
    if (!plan)
    {
        Check(Contains(plan.error().message, "api_key"),
              "steam anonymous=false: mentions api_key");
        Check(Contains(plan.error().message, "remote_anonymous=false"),
              "steam anonymous=false: mentions the setting");
    }
    Check(http.requests.empty(), "steam anonymous=false: no request sent");

    // ... and works once a key is configured.
    FakeHttpTransport keyed;
    keyed.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        if (IsCollectionRequest(request))
            return OkBody(EmptyCollectionJson(), request);
        if (IsDetailsRequest(request))
            return OkBody(SteamDetailsJson({SteamFileDetail(
                              7u, "y.vpk", "https://cdn.example.test/y.vpk",
                              "2", "Keyed")}),
                          request);
        return Result<HttpResponse>(Fail("unexpected " + request.url));
    };
    RemoteConfig keyed_options;
    keyed_options.anonymous = false;
    keyed_options.steam.api_key = std::string("abc123");
    const auto keyed_resolver = MakeResolver(keyed, keyed_options);
    const auto keyed_plan = keyed_resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=7"),
        CancellationToken{});
    Check(keyed_plan.has_value(), "steam anonymous=false: resolves with key");
    if (keyed.requests.size() == 2)
    {
        Check(Contains(keyed.requests[0].body, "key=abc123"),
              "steam anonymous=false: key in collection body");
        Check(Contains(keyed.requests[1].body, "key=abc123"),
              "steam anonymous=false: key in details body");
    }
    else
    {
        Check(false, "steam anonymous=false: two requests with key");
    }
}

void TestSteamProxyFailover()
{
    using namespace bucket_sync;
    const RemoteUrl url =
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=555");

    auto make_resolver = [](FakeHttpTransport &http, std::string primary,
                            std::vector<std::string> fallbacks,
                            unsigned failover_after,
                            std::vector<std::string> *logs,
                            std::optional<std::string> api_key = std::nullopt)
        -> std::unique_ptr<RemoteResolver> {
        RemoteConfig options;
        options.steam.api_base = std::move(primary);
        options.steam.api_fallbacks = std::move(fallbacks);
        options.steam.failover_after = failover_after;
        options.steam.api_key = std::move(api_key);
        return MakeRemoteResolver(
            http, std::move(options),
            [logs](std::string_view message) {
                if (logs != nullptr)
                    logs->emplace_back(message);
            });
    };

    {
        FakeHttpTransport http;
        unsigned primary = 0;
        unsigned backup = 0;
        bool primary_saw_key = false;
        bool backup_saw_key = false;
        http.handler = [&](const HttpRequest &request)
            -> Result<HttpResponse> {
            if (request.url.rfind("https://primary.test/", 0) == 0)
            {
                ++primary;
                primary_saw_key =
                    primary_saw_key ||
                    request.body.find("key=secret-key") != std::string::npos;
                return Result<HttpResponse>(MakeHttpResponse(503, "down"));
            }
            if (request.url.rfind("https://backup.test/", 0) == 0)
            {
                ++backup;
                backup_saw_key =
                    backup_saw_key ||
                    request.body.find("key=secret-key") != std::string::npos;
                if (IsCollectionRequest(request))
                    return OkBody(EmptyCollectionJson(), request);
                if (IsDetailsRequest(request))
                    return OkBody(
                        SteamDetailsJson({SteamFileDetail(
                            555, "proxy.vpk", "https://cdn.test/proxy.vpk",
                            "10", "proxy item")}),
                        request);
            }
            return Result<HttpResponse>(Fail("unexpected url"));
        };
        std::vector<std::string> logs;
        auto resolver = make_resolver(http, "https://primary.test",
                                      {"https://backup.test"}, 2, &logs,
                                      std::string("secret-key"));
        CancellationToken token;
        Check(!resolver->Resolve(url, token).has_value(),
              "proxy: first attempt fails on primary");
        const auto second = resolver->Resolve(url, token);
        Check(second.has_value(), "proxy: backup resolves after threshold");
        Check(primary == 2, "proxy: primary hit exactly failover_after times");
        Check(backup >= 2, "proxy: collection and details use backup");
        bool saw_failover = false;
        for (const std::string &log : logs)
            saw_failover = saw_failover ||
                           log.find("steam api failover") != std::string::npos;
        Check(saw_failover, "proxy: failover warning logged");
        Check(primary_saw_key, "proxy: primary receives the API key");
        Check(!backup_saw_key, "proxy: fallback never receives the API key");
    }

    {
        // A collection goes through the backup proxy: children are expanded
        // and each child gets its own file_url; no download traffic is proxied.
        FakeHttpTransport http;
        unsigned primary = 0;
        http.handler = [&](const HttpRequest &request)
            -> Result<HttpResponse> {
            if (request.url.rfind("https://primary.test/", 0) == 0)
            {
                ++primary;
                return Result<HttpResponse>(MakeHttpResponse(503, "down"));
            }
            if (IsCollectionRequest(request))
                return OkBody(
                    SteamCollectionJson(777, {{111, 2}, {112, 1}}), request);
            if (IsDetailsRequest(request))
            {
                std::vector<std::string> details;
                for (const std::uint64_t id : BodyIds(request.body))
                    details.push_back(SteamFileDetail(
                        id, std::to_string(id) + ".vpk",
                        "https://cdn.test/" + std::to_string(id) + ".vpk",
                        "10", "item"));
                return OkBody(SteamDetailsJson(details), request);
            }
            return Result<HttpResponse>(Fail("unexpected url"));
        };
        auto resolver = make_resolver(http, "https://primary.test",
                                      {"https://backup.test"}, 2, nullptr);
        CancellationToken token;
        const RemoteUrl collection =
            SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=777");
        Check(!resolver->Resolve(collection, token).has_value(),
              "proxy collection: first attempt fails");
        const auto plan = resolver->Resolve(collection, token);
        Check(plan.has_value(), "proxy collection: backup expands children");
        if (plan)
        {
            Check(plan->parts.size() == 2,
                  "proxy collection: two children");
            Check(plan->parts[0].filename == "112.vpk" &&
                      plan->parts[1].filename == "111.vpk",
                  "proxy collection: sortorder preserved");
        }
        Check(primary == 2, "proxy collection: same failover threshold");
    }

    {
        FakeHttpTransport http;
        unsigned backup = 0;
        http.handler = [&](const HttpRequest &request)
            -> Result<HttpResponse> {
            if (request.url.rfind("https://primary.test/", 0) == 0)
                return Result<HttpResponse>(MakeHttpResponse(404, "not found"));
            ++backup;
            return Result<HttpResponse>(MakeHttpResponse(200, "{}"));
        };
        auto resolver = make_resolver(http, "https://primary.test",
                                      {"https://backup.test"}, 2, nullptr);
        CancellationToken token;
        Check(!resolver->Resolve(url, token).has_value(),
              "proxy: permanent 404 fails");
        Check(!resolver->Resolve(url, token).has_value(),
              "proxy: permanent 404 keeps failing");
        Check(backup == 0, "proxy: 404 never switches endpoint");
    }

    {
        FakeHttpTransport http;
        unsigned primary = 0;
        unsigned backup = 0;
        http.handler = [&](const HttpRequest &request)
            -> Result<HttpResponse> {
            if (request.url.rfind("https://primary.test/", 0) == 0)
            {
                ++primary;
                return Result<HttpResponse>(MakeHttpResponse(503, "down"));
            }
            ++backup;
            return Result<HttpResponse>(MakeHttpResponse(200, "{}"));
        };
        auto resolver = make_resolver(http, "https://primary.test",
                                      {"https://backup.test"}, 0, nullptr);
        CancellationToken token;
        Check(!resolver->Resolve(url, token).has_value(),
              "proxy: failover_after=0 fails");
        Check(primary == 1 && backup == 0,
              "proxy: failover_after=0 never switches");
    }
}


void TestSteamWorkshopDownloaderProvider()
{
    const std::string root = SteamFileDetailWithChildren(
        1586923137, "root.vpk", "https://cdn.test/root.vpk", "10",
        "Chernobyl: Part 2", 0, {{10, 1}, {11, 2}});
    const std::string child10 = SteamFileDetailWithChildren(
        10, "10.vpk", "https://cdn.test/10.vpk", "10", "required 10", 0, {});
    const std::string child11 = SteamFileDetailWithChildren(
        11, "11.vpk", "https://cdn.test/11.vpk", "10", "required 11", 0, {});
    const std::string body = "[" + root + "," + child10 + "," + child11 + "]";

    FakeHttpTransport http;
    http.handler = [body](const HttpRequest &request)
        -> Result<HttpResponse> {
        if (request.method != "POST" ||
            request.url != "https://swd.test/api/details/file")
            return Result<HttpResponse>(Fail("unexpected swd request"));
        if (!Contains(request.body, "1586923137"))
            return Result<HttpResponse>(Fail("missing swd id"));
        return OkBody(body, request);
    };

    RemoteConfig options;
    options.steam.details_api = SteamDetailsApi::SteamWorkshopDownloader;
    options.steam.swd_endpoint = "https://swd.test/api/details/file";
    const auto resolver = MakeResolver(http, options, nullptr);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=1586923137"),
        CancellationToken{});
    Check(plan.has_value(), "swd provider: resolves");
    if (plan)
    {
        Check(plan->parts.size() == 3, "swd provider: parts");
        if (plan->parts.size() == 3)
        {
            Check(plan->parts[0].filename == "10.vpk" &&
                      plan->parts[1].filename == "11.vpk" &&
                      plan->parts[2].filename == "root.vpk",
                  "swd provider: required items precede parent");
        }
    }
}

void TestSteamDegradedDetailsFallback()
{
    const std::string root = SteamFileDetailWithChildren(
        42, "root.vpk", "https://cdn.test/root.vpk", "10", "root", 0, {});
    FakeHttpTransport http;
    http.handler = [root](const HttpRequest &request)
        -> Result<HttpResponse> {
        if (request.method == "GET" &&
            Contains(request.url, "IPublishedFileService/GetDetails"))
            return Result<HttpResponse>(MakeHttpResponse(503, "down"));
        if (request.method == "POST" &&
            request.url == "https://swd.test/api/details/file")
            return OkBody("[" + root + "]", request);
        return Result<HttpResponse>(Fail("unexpected degraded request"));
    };

    RemoteConfig options;
    options.steam.details_api = SteamDetailsApi::PublishedFileService;
    options.steam.api_base = "https://api.test";
    options.steam.swd_endpoint = "https://swd.test/api/details/file";
    options.steam.degraded_swd = true;
    std::vector<std::string> logs;
    const auto resolver = MakeResolver(http, options, &logs);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=42"),
        CancellationToken{});
    Check(plan.has_value(), "degraded: swd used after official failure");
    bool saw_degraded = false;
    for (const std::string &line : logs)
        saw_degraded = saw_degraded ||
                       Contains(line, "degraded fallback");
    Check(saw_degraded, "degraded: warning logged");
}


void TestSteamRequiredItems()
{
    auto make_details_handler =
        [](std::map<std::uint64_t, std::string> *data) {
            return [data](const HttpRequest &request)
                       -> Result<HttpResponse> {
                if (!IsDetailsServiceRequest(request))
                    return Result<HttpResponse>(Fail("unexpected " + request.url));
                std::vector<std::string> details;
                for (const std::uint64_t id : PublishedIds(request.url))
                {
                    const auto found = data->find(id);
                    if (found != data->end())
                        details.push_back(found->second);
                }
                return OkBody(SteamDetailsJson(details), request);
            };
        };

    {
        std::map<std::uint64_t, std::string> data;
        data[1586923137] = SteamFileDetailWithChildren(
            1586923137, "root.vpk", "https://cdn.test/root.vpk", "10",
            "Chernobyl: Part 2", 0, {{10, 1}, {11, 2}});
        data[10] = SteamFileDetailWithChildren(
            10, "10.vpk", "https://cdn.test/10.vpk", "10", "required 10", 0,
            {});
        data[11] = SteamFileDetailWithChildren(
            11, "11.vpk", "https://cdn.test/11.vpk", "10", "required 11", 0,
            {{12, 1}});
        data[12] = SteamFileDetailWithChildren(
            12, "12.vpk", "https://cdn.test/12.vpk", "10", "required 12", 0,
            {});

        FakeHttpTransport http;
        http.handler = make_details_handler(&data);
        RemoteConfig options;
        options.steam.details_api = SteamDetailsApi::PublishedFileService;
        std::vector<std::string> logs;
        const auto resolver = MakeResolver(http, options, &logs);
        const auto plan = resolver->Resolve(
            SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=1586923137"),
            CancellationToken{});
        Check(plan.has_value(), "required items: resolves");
        if (plan)
        {
            Check(plan->parts.size() == 4, "required items: all parts");
            if (plan->parts.size() == 4)
            {
                Check(plan->parts[0].filename == "10.vpk" &&
                          plan->parts[1].filename == "12.vpk" &&
                          plan->parts[2].filename == "11.vpk" &&
                          plan->parts[3].filename == "root.vpk",
                      "required items: dependencies precede parent, deduped");
            }
            Check(plan->name == "Chernobyl: Part 2",
                  "required items: root title kept");
        }
    }

    {
        std::map<std::uint64_t, std::string> data;
        data[40] = SteamFileDetailWithChildren(
            40, "40.vpk", "https://cdn.test/40.vpk", "10", "root", 0,
            {{41, 1}});
        data[41] = SteamFileDetailWithChildren(
            41, "41.vpk", "https://cdn.test/41.vpk", "10", "child", 0,
            {{40, 1}});
        FakeHttpTransport http;
        http.handler = make_details_handler(&data);
        RemoteConfig options;
        options.steam.details_api = SteamDetailsApi::PublishedFileService;
        const auto resolver = MakeResolver(http, options, nullptr);
        const auto plan = resolver->Resolve(
            SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=40"),
            CancellationToken{});
        Check(plan.has_value(), "required items: cycle is cut and deduped");
        if (plan)
        {
            Check(plan->parts.size() == 2,
                  "required items: cycle emits each node once");
            if (plan->parts.size() == 2)
                Check(plan->parts[0].filename == "41.vpk" &&
                          plan->parts[1].filename == "40.vpk",
                      "required items: cycle child precedes parent");
        }
    }

    {
        std::map<std::uint64_t, std::string> data;
        data[50] = SteamFileDetailWithChildren(
            50, "50.vpk", "https://cdn.test/50.vpk", "10", "root", 0,
            {{51, 1}});
        data[51] = SteamFileDetailWithChildren(
            51, "", "", "0", "", 0, {}, 9);
        FakeHttpTransport http;
        http.handler = make_details_handler(&data);
        RemoteConfig options;
        options.steam.details_api = SteamDetailsApi::PublishedFileService;
        const auto resolver = MakeResolver(http, options, nullptr);
        const auto plan = resolver->Resolve(
            SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=50"),
            CancellationToken{});
        Check(!plan.has_value(), "required items: missing required fails");
        if (!plan)
            Check(Contains(plan.error().message, "required item 51"),
                  "required items: missing id reported");
    }

    {
        std::map<std::uint64_t, std::string> data;
        data[60] = SteamFileDetailWithChildren(
            60, "", "", "0", "collection", 2, {{61, 1}, {62, 2}});
        data[61] = SteamFileDetailWithChildren(
            61, "61.vpk", "https://cdn.test/61.vpk", "10", "member", 0,
            {{63, 1}});
        data[62] = SteamFileDetailWithChildren(
            62, "62.vpk", "https://cdn.test/62.vpk", "10", "member", 0, {});
        data[63] = SteamFileDetailWithChildren(
            63, "63.vpk", "https://cdn.test/63.vpk", "10", "required", 0, {});
        FakeHttpTransport http;
        http.handler = make_details_handler(&data);
        RemoteConfig options;
        options.steam.details_api = SteamDetailsApi::PublishedFileService;
        const auto resolver = MakeResolver(http, options, nullptr);
        const auto plan = resolver->Resolve(
            SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=60"),
            CancellationToken{});
        Check(plan.has_value(), "required items: collection resolves");
        if (plan)
        {
            Check(plan->parts.size() == 3, "required items: collection parts");
            if (plan->parts.size() == 3)
            {
                Check(plan->parts[0].filename == "63.vpk" &&
                          plan->parts[1].filename == "61.vpk" &&
                          plan->parts[2].filename == "62.vpk",
                      "required items: collection dependency precedes member");
            }
        }
    }
}


void TestSteamCollectionSkipsUnavailableChildren()
{
    FakeHttpTransport http;
    http.handler = [&](const HttpRequest &request) -> Result<HttpResponse> {
        if (IsCollectionRequest(request))
            return OkBody(SteamCollectionJson(888, {{1, 1}, {2, 2}, {3, 3}}),
                          request);
        if (IsDetailsRequest(request))
        {
            std::vector<std::string> details;
            for (const std::uint64_t id : BodyIds(request.body))
            {
                if (id == 2)
                    continue; // omitted from the response
                if (id == 3)
                {
                    details.push_back(R"({"publishedfileid":"3","result":9})");
                    continue;
                }
                details.push_back(SteamFileDetail(
                    id, std::to_string(id) + ".vpk",
                    "https://cdn.test/" + std::to_string(id) + ".vpk", "10",
                    "item"));
            }
            return OkBody(SteamDetailsJson(details), request);
        }
        return Result<HttpResponse>(Fail("unexpected url"));
    };
    std::vector<std::string> logs;
    const auto resolver = MakeResolver(http, RemoteConfig{}, &logs);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=888"),
        CancellationToken{});
    Check(plan.has_value(), "collection skip: resolves remaining children");
    if (plan)
    {
        Check(plan->parts.size() == 1, "collection skip: one child remains");
        Check(!plan->parts.empty() && plan->parts[0].filename == "1.vpk",
              "collection skip: available child kept");
    }
    bool saw_skip = false;
    for (const std::string &line : logs)
        saw_skip = saw_skip ||
                   line.find("skipped") != std::string::npos;
    Check(saw_skip, "collection skip: warning logged");
}


void TestSteamCollectionChunking()
{
    constexpr std::uint64_t kCollectionId = 9000;
    std::vector<std::pair<std::uint64_t, int>> children;
    for (int i = 0; i < 101; ++i)
        children.emplace_back(1000u + static_cast<std::uint64_t>(i), i);

    FakeHttpTransport http;
    http.handler = [children](const HttpRequest &request)
        -> Result<HttpResponse> {
        if (IsCollectionRequest(request))
            return OkBody(SteamCollectionJson(kCollectionId, children),
                          request);
        if (IsDetailsRequest(request))
        {
            std::vector<std::string> details;
            for (const std::uint64_t id : BodyIds(request.body))
                details.push_back(SteamFileDetail(
                    id, std::to_string(id) + ".vpk",
                    "https://cdn.example.test/" + std::to_string(id) + ".vpk",
                    "1024", "item " + std::to_string(id)));
            return OkBody(SteamDetailsJson(details), request);
        }
        return Result<HttpResponse>(Fail("unexpected " + request.url));
    };

    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/"
                 "?id=9000"),
        CancellationToken{});
    Check(plan.has_value(), "steam chunking: resolves");
    if (!plan)
    {
        std::cerr << "  error: " << plan.error().message << '\n';
        return;
    }
    Check(plan->parts.size() == 101, "steam chunking: 101 parts");
    Check(http.requests.size() == 3, "steam chunking: three requests");
    if (http.requests.size() == 3)
    {
        CheckEq(http.requests[1].url,
                "https://api.steampowered.com/ISteamRemoteStorage/"
                "GetPublishedFileDetails/v1/",
                "steam chunking: first chunk url");
        Check(Contains(http.requests[1].body, "itemcount=100"),
              "steam chunking: first chunk size");
        Check(BodyIds(http.requests[1].body).size() == 100,
              "steam chunking: first chunk ids");
        Check(Contains(http.requests[2].body, "itemcount=1"),
              "steam chunking: second chunk size");
        Check(BodyIds(http.requests[2].body).size() == 1,
              "steam chunking: second chunk ids");
    }
    for (std::size_t i = 0; i < plan->parts.size(); ++i)
    {
        CheckEq(plan->parts[i].url,
                "https://cdn.example.test/" + std::to_string(1000 + i) +
                    ".vpk",
                "steam chunking: ordered part url");
    }
}

void TestSteamCancellation()
{
    FakeHttpTransport http;
    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    CancellationToken token;
    token.RequestCancel();
    const auto plan = resolver->Resolve(
        SteamUrl("https://steamcommunity.com/sharedfiles/filedetails/?id=1"),
        token);
    Check(!plan.has_value(), "steam cancellation: fails");
    if (!plan)
        Check(Contains(plan.error().message, "cancelled"),
              "steam cancellation: message");
    Check(http.requests.empty(), "steam cancellation: no request");
}

void TestSteamUnsupportedUrl()
{
    FakeHttpTransport http;
    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        SteamUrl("https://example.com/sharedfiles/filedetails/?id=1"),
        CancellationToken{});
    Check(!plan.has_value(), "steam unsupported url: fails");
    if (!plan)
        Check(Contains(plan.error().message, "unsupported Steam"),
              "steam unsupported url: message");
    Check(http.requests.empty(), "steam unsupported url: no request");
}

// --------------------------------------------------------- gamemaps tests

void TestGamemapsAbsoluteLink()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &) -> Result<HttpResponse> {
        return Result<HttpResponse>(MakeHttpResponse(
            200,
            R"(<html><body><a class="btn download-button" href="https://cdn.example.test/files/36516/map_pack.zip">Download map</a></body></html>)",
            {}, "https://www.gamemaps.com/details/36516-slug"));
    };
    RemoteConfig options;
    options.user_agent = "TestAgent/2.0";
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        GamemapsUrl("https://www.gamemaps.com/details/36516-slug"),
        CancellationToken{});
    Check(plan.has_value(), "gamemaps absolute: resolves");
    if (!plan)
    {
        std::cerr << "  error: " << plan.error().message << '\n';
        return;
    }
    CheckEq(plan->name, "gamemaps 36516", "gamemaps absolute: plan name");
    Check(plan->parts.size() == 1, "gamemaps absolute: one part");
    if (plan->parts.size() == 1)
    {
        CheckEq(plan->parts[0].url,
                "https://cdn.example.test/files/36516/map_pack.zip",
                "gamemaps absolute: part url");
        CheckEq(plan->parts[0].filename, "map_pack.zip",
                "gamemaps absolute: filename");
        Check(!plan->parts[0].size_known, "gamemaps absolute: size unknown");
        CheckEq(plan->parts[0].headers[0].value,
                "https://www.gamemaps.com/details/36516-slug",
                "gamemaps absolute: referer");
    }
    Check(http.requests.size() == 1, "gamemaps absolute: one request");
    if (http.requests.size() == 1)
    {
        CheckEq(http.requests[0].method, "GET", "gamemaps absolute: method");
        CheckEq(http.requests[0].url,
                "https://www.gamemaps.com/details/36516-slug",
                "gamemaps absolute: detail url");
        Check(HasHeaderValue(http.requests[0], "User-Agent",
                             options.user_agent),
              "gamemaps absolute: user agent");
        Check(HasHeaderValue(http.requests[0], "Accept-Language",
                             "en-US,en;q=0.9"),
              "gamemaps absolute: accept language");
    }
}

void TestGamemapsRelativeLink()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &) -> Result<HttpResponse> {
        return Result<HttpResponse>(MakeHttpResponse(
            200,
            R"(<html><body><div><a href="/download/36516?token=abc&amp;x=1">download</a></div></body></html>)",
            {}, "https://www.gamemaps.com/details/36516"));
    };
    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        GamemapsUrl("https://www.gamemaps.com/details/36516"),
        CancellationToken{});
    Check(plan.has_value(), "gamemaps relative: resolves");
    if (!plan)
    {
        std::cerr << "  error: " << plan.error().message << '\n';
        return;
    }
    Check(plan->parts.size() == 1, "gamemaps relative: one part");
    if (plan->parts.size() == 1)
    {
        CheckEq(plan->parts[0].url,
                "https://www.gamemaps.com/download/36516?token=abc&x=1",
                "gamemaps relative: resolved url");
        CheckEq(plan->parts[0].filename, "36516",
                "gamemaps relative: basename filename");
    }
}

void TestGamemapsNoLink()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        return Result<HttpResponse>(
            MakeHttpResponse(200, "<html><body>no files</body></html>", {},
                             request.url));
    };
    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        GamemapsUrl("https://www.gamemaps.com/details/1234"),
        CancellationToken{});
    Check(!plan.has_value(), "gamemaps no link: fails");
    if (!plan)
    {
        Check(Contains(plan.error().message, "gamemaps resolution failed"),
              "gamemaps no link: message");
        Check(Contains(plan.error().message, "no download link"),
              "gamemaps no link: detail");
    }
}

void TestGamemapsStatusError()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        return Result<HttpResponse>(
            MakeHttpResponse(403, "cloudflare says no", {}, request.url));
    };
    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        GamemapsUrl("https://www.gamemaps.com/details/4321"),
        CancellationToken{});
    Check(!plan.has_value(), "gamemaps 403: fails");
    if (!plan)
    {
        Check(Contains(plan.error().message, "gamemaps resolution failed"),
              "gamemaps 403: message prefix");
        Check(Contains(plan.error().message, "403"), "gamemaps 403: status");
    }
}

void TestGamemapsLoginFallback()
{
    FakeHttpTransport http;
    std::vector<std::string> logs;
    int detail_gets = 0;
    http.handler = [&detail_gets](const HttpRequest &request)
        -> Result<HttpResponse> {
        if (request.method == "POST" && Contains(request.url, "/login"))
        {
            return Result<HttpResponse>(
                MakeHttpResponse(200, "<html>welcome</html>", {},
                                 request.url));
        }
        if (request.method == "GET" && Contains(request.url, "/login"))
        {
            return Result<HttpResponse>(MakeHttpResponse(
                200,
                R"(<html><form method="post" action="/login"><input type="hidden" name="_token" value="tok-abc123"><input type="text" name="username"><input type="password" name="password"></form></html>)",
                {}, request.url));
        }
        if (request.method == "GET")
        {
            ++detail_gets;
            if (detail_gets == 1)
            {
                return Result<HttpResponse>(MakeHttpResponse(
                    200,
                    R"(<html><form action="/login"><input type="text" name="username"><input type="password" name="password"></form></html>)",
                    {}, request.url));
            }
            return Result<HttpResponse>(MakeHttpResponse(
                200,
                R"(<html><a class="download" href="https://cdn.example.test/files/36516/map.zip">Download</a></html>)",
                {}, request.url));
        }
        return Result<HttpResponse>(Fail("unexpected " + request.method + " " +
                                         request.url));
    };

    RemoteConfig options;
    options.gamemaps.username = std::string("alice");
    options.gamemaps.password = std::string("s3cret!");
    const auto resolver = MakeResolver(http, options, &logs);
    const auto plan = resolver->Resolve(
        GamemapsUrl("https://www.gamemaps.com/details/36516"),
        CancellationToken{});
    Check(plan.has_value(), "gamemaps login: resolves");
    if (!plan)
    {
        std::cerr << "  error: " << plan.error().message << '\n';
        return;
    }
    Check(plan->parts.size() == 1, "gamemaps login: one part");
    Check(http.requests.size() == 4, "gamemaps login: four requests");
    if (http.requests.size() == 4)
    {
        CheckEq(http.requests[0].method, "GET", "gamemaps login: detail get");
        CheckEq(http.requests[1].method, "GET", "gamemaps login: login get");
        CheckEq(http.requests[1].url, "https://www.gamemaps.com/login",
                "gamemaps login: login url");
        CheckEq(http.requests[2].method, "POST", "gamemaps login: login post");
        Check(Contains(http.requests[2].body, "username=alice"),
              "gamemaps login: username field");
        Check(Contains(http.requests[2].body, "password=s3cret%21"),
              "gamemaps login: password field encoded");
        Check(Contains(http.requests[2].body, "_token=tok-abc123"),
              "gamemaps login: csrf token field");
        CheckEq(http.requests[3].method, "GET",
                "gamemaps login: retried detail get");
    }
    for (const std::string &line : logs)
    {
        Check(!Contains(line, "alice"), "gamemaps login: username not logged");
        Check(!Contains(line, "s3cret"), "gamemaps login: password not logged");
        Check(!Contains(line, "tok-abc123"),
              "gamemaps login: token not logged");
    }
}

void TestGamemapsLoginSkippedWithoutCredentials()
{
    FakeHttpTransport http;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        return Result<HttpResponse>(MakeHttpResponse(
            200,
            R"(<html><form action="/login"><input type="password" name="password"></form></html>)",
            {}, request.url));
    };
    RemoteConfig options;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        GamemapsUrl("https://www.gamemaps.com/details/36516"),
        CancellationToken{});
    Check(!plan.has_value(), "gamemaps login skipped: fails");
    Check(http.requests.size() == 1,
          "gamemaps login skipped: only the detail page");
}

void TestGamemapsAnonymousGate()
{
    FakeHttpTransport http;
    RemoteConfig options;
    options.anonymous = false;
    const auto resolver = MakeResolver(http, options);
    const auto plan = resolver->Resolve(
        GamemapsUrl("https://www.gamemaps.com/details/36516"),
        CancellationToken{});
    Check(!plan.has_value(), "gamemaps anonymous=false: fails without creds");
    if (!plan)
    {
        Check(Contains(plan.error().message, "remote_anonymous=false"),
              "gamemaps anonymous=false: mentions the setting");
        Check(Contains(plan.error().message, "credentials"),
              "gamemaps anonymous=false: mentions credentials");
    }
    Check(http.requests.empty(), "gamemaps anonymous=false: no request sent");

    FakeHttpTransport with_creds;
    with_creds.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        return Result<HttpResponse>(MakeHttpResponse(
            200,
            R"(<html><a class="download" href="https://cdn.example.test/m.zip">Download</a></html>)",
            {}, request.url));
    };
    RemoteConfig creds_options;
    creds_options.anonymous = false;
    creds_options.gamemaps.username = std::string("alice");
    creds_options.gamemaps.password = std::string("s3cret");
    const auto creds_resolver = MakeResolver(with_creds, creds_options);
    const auto creds_plan = creds_resolver->Resolve(
        GamemapsUrl("https://www.gamemaps.com/details/36516"),
        CancellationToken{});
    Check(creds_plan.has_value(),
          "gamemaps anonymous=false: resolves with credentials");
}

void TestGamemapsLoginFailureRedaction()
{
    FakeHttpTransport http;
    std::vector<std::string> logs;
    http.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        if (request.method == "POST" && Contains(request.url, "/login"))
        {
            // A failing login page may echo the submitted credentials.
            return Result<HttpResponse>(MakeHttpResponse(
                500, "bad login alice s3cret! token tok-abc123", {},
                request.url));
        }
        if (Contains(request.url, "/login"))
        {
            return Result<HttpResponse>(MakeHttpResponse(
                200,
                R"(<html><form action="/login"><input type="hidden" name="_token" value="tok-abc123"><input type="password" name="password"></form></html>)",
                {}, request.url));
        }
        return Result<HttpResponse>(MakeHttpResponse(
            200,
            R"(<html><form action="/login"><input type="password" name="password"></form></html>)",
            {}, request.url));
    };

    RemoteConfig options;
    options.gamemaps.username = std::string("alice");
    options.gamemaps.password = std::string("s3cret!");
    const auto resolver = MakeResolver(http, options, &logs);
    const auto plan = resolver->Resolve(
        GamemapsUrl("https://www.gamemaps.com/details/36516"),
        CancellationToken{});
    Check(!plan.has_value(), "gamemaps login failure: fails");
    if (!plan)
    {
        Check(Contains(plan.error().message, "gamemaps resolution failed"),
              "gamemaps login failure: message prefix");
        Check(!Contains(plan.error().message, "alice"),
              "gamemaps login failure: username not in error");
        Check(!Contains(plan.error().message, "s3cret"),
              "gamemaps login failure: password not in error");
        Check(!Contains(plan.error().message, "tok-abc123"),
              "gamemaps login failure: token not in error");
    }
    for (const std::string &line : logs)
    {
        Check(!Contains(line, "alice"),
              "gamemaps login failure: username not logged");
        Check(!Contains(line, "s3cret"),
              "gamemaps login failure: password not logged");
        Check(!Contains(line, "tok-abc123"),
              "gamemaps login failure: token not logged");
    }
}

// -------------------------------------------------- concurrency smoke test

// 8 downloader-style workers read disjoint ranges of one HttpByteSource over
// a shared (FakeHttpTransport is mutex-protected) transport. This exercises
// the same path the chunked downloader uses with options.download.threads workers.
void TestConcurrentRangeReads()
{
    constexpr std::uint64_t kSize = 8 * 1024;
    constexpr std::size_t kChunk = 64;
    constexpr unsigned kThreads = 8;

    FakeHttpTransport transport;
    transport.handler = [](const HttpRequest &request) -> Result<HttpResponse> {
        std::uint64_t start = 0;
        std::uint64_t end = 0;
        bool has_range = false;
        for (const HttpHeader &header : request.headers)
        {
            if (header.name != "Range")
                continue;
            const std::size_t dash = header.value.find('-');
            if (!header.value.starts_with("bytes=") ||
                dash == std::string::npos)
                continue;
            start = static_cast<std::uint64_t>(
                std::stoull(header.value.substr(6, dash - 6)));
            end = static_cast<std::uint64_t>(
                std::stoull(header.value.substr(dash + 1)));
            has_range = true;
            break;
        }
        if (!has_range || end < start || end >= kSize)
            return Result<HttpResponse>(Fail("bad range request"));
        std::string body;
        body.reserve(static_cast<std::size_t>(end - start + 1));
        for (std::uint64_t i = start; i <= end; ++i)
            body.push_back(static_cast<char>('a' + (i % 26)));
        return Result<HttpResponse>(MakeHttpResponse(
            206, std::move(body),
            {HttpHeader{"Content-Range", "bytes " + std::to_string(start) +
                                            "-" + std::to_string(end) + "/" +
                                            std::to_string(kSize)}}));
    };

    FetchPart part;
    part.url = "https://cdn.example.test/concurrent.bin";
    part.filename = "concurrent.bin";
    part.size = kSize;
    part.size_known = true;
    HttpByteSource source(transport, part);

    std::atomic<int> mismatches{0};
    std::vector<std::thread> threads;
    threads.reserve(kThreads);
    for (unsigned worker = 0; worker < kThreads; ++worker)
    {
        threads.emplace_back([&source, &mismatches, worker]() {
            std::array<std::byte, kChunk> storage{};
            const auto buffer = std::span(storage);
            for (std::uint64_t chunk = worker; chunk * kChunk < kSize;
                 chunk += kThreads)
            {
                const std::uint64_t offset = chunk * kChunk;
                const auto read = source.ReadRange(offset, buffer);
                if (!read)
                {
                    ++mismatches;
                    continue;
                }
                for (std::size_t i = 0; i < kChunk; ++i)
                {
                    const auto expected = static_cast<std::byte>(
                        'a' + ((offset + i) % 26));
                    if (buffer[i] != expected)
                    {
                        ++mismatches;
                        break;
                    }
                }
            }
        });
    }
    for (std::thread &thread : threads)
        thread.join();

    Check(mismatches.load() == 0, "concurrent range reads: content");
    Check(transport.RequestCount() == kSize / kChunk,
          "concurrent range reads: one request per chunk");
}

// ------------------------------------------------------------------- main

} // namespace

int main()
{
    TestFormEncode();
    TestSanitize();
    TestSteamUrl();
    TestGamemapsUrl();
    TestHttpByteSource();
    TestSteamSingleItem();
    TestSteamCollection();
    TestSteamMissingResult();
    TestSteamNoDownload();
    TestSteamFilenameFallbacks();
    TestSteamStatusErrors();
    TestSteamApiKey();
    TestSteamAnonymousPolicy();
    TestSteamProxyFailover();
    TestSteamWorkshopDownloaderProvider();
    TestSteamDegradedDetailsFallback();
    TestSteamRequiredItems();
    TestSteamCollectionSkipsUnavailableChildren();
    TestSteamCollectionChunking();
    TestSteamCancellation();
    TestSteamUnsupportedUrl();
    TestGamemapsAbsoluteLink();
    TestGamemapsRelativeLink();
    TestGamemapsNoLink();
    TestGamemapsStatusError();
    TestGamemapsLoginFallback();
    TestGamemapsLoginSkippedWithoutCredentials();
    TestGamemapsAnonymousGate();
    TestGamemapsLoginFailureRedaction();
    TestConcurrentRangeReads();

    if (g_failures != 0)
    {
        std::cerr << g_failures << " failure(s)\n";
        return 1;
    }
    std::cout << "remote tests passed\n";
    return 0;
}
