// Deterministic fault-injection and crash-consistency tests for the remote URL
// layer (resolver + HttpByteSource), the streaming/after archive pipeline and
// the state manifest. Everything runs against in-memory fakes; no network and
// no real backend are used.
//
// Each test builds a fresh temp root, injects one concrete fault (HTTP status,
// truncated body, corrupt archive, malformed state, cancellation, ...) and
// asserts what survives on disk. Failures accumulate so one run reports every
// regression instead of only the first one.

#include "bucket_sync/downloader.h"
#include "bucket_sync/http.h"
#include "bucket_sync/remote.h"
#include "bucket_sync/sha256.h"
#include "bucket_sync/state_store.h"
#ifdef BUCKET_ARCHIVE_ENABLED
#include "bucket_sync/archive.h"
#endif

#include "fake_http.h"
#include "fake_resolver.h"
#include "maintenance_test_helpers.h"

#ifdef BUCKET_ARCHIVE_ENABLED
#include <archive.h>
#include <archive_entry.h>
#endif

#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <functional>
#include <iostream>
#include <map>
#include <memory>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace
{

namespace fs = std::filesystem;
using namespace bucket_sync;

int g_failures = 0;

OwnershipRepository TestOwnership(const SyncConfig &config)
{
    return OwnershipRepository(config.options.state_path);
}

void Check(bool condition, std::string_view what)
{
    if (!condition)
    {
        std::cerr << "FAIL: " << what << '\n';
        ++g_failures;
    }
}

bool Contains(std::string_view haystack, std::string_view needle)
{
    return haystack.find(needle) != std::string_view::npos;
}

void CheckContains(std::string_view haystack, std::string_view needle,
                   std::string_view what)
{
    if (!Contains(haystack, needle))
    {
        std::cerr << "FAIL: " << what << " (got '" << haystack << "')\n";
        ++g_failures;
    }
}

std::string ReadAll(const fs::path &path)
{
    std::ifstream input(path, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(input), {});
}

bool WriteAll(const fs::path &path, std::string_view data)
{
    std::ofstream output(path, std::ios::binary | std::ios::trunc);
    if (!output)
        return false;
    output.write(data.data(), static_cast<std::streamsize>(data.size()));
    return static_cast<bool>(output);
}

#ifdef BUCKET_ARCHIVE_ENABLED
std::string RandomBytes(std::size_t size)
{
    std::string out(size, '\0');
    std::uint32_t state = 0x9e3779b9u;
    for (char &byte : out)
    {
        state ^= state << 13;
        state ^= state >> 17;
        state ^= state << 5;
        byte = static_cast<char>(state >> 24);
    }
    return out;
}
#endif

class TempDir
{
public:
    explicit TempDir(std::string_view tag)
    {
        path_ = fs::temp_directory_path() /
                ("bucket_sync_fault_" + std::string(tag) + "_" +
                 std::to_string(std::rand()));
        std::error_code ec;
        fs::create_directories(path_, ec);
    }

    ~TempDir()
    {
        std::error_code ec;
        fs::remove_all(path_, ec);
    }

    TempDir(const TempDir &) = delete;
    TempDir &operator=(const TempDir &) = delete;

    [[nodiscard]] const fs::path &path() const { return path_; }

private:
    fs::path path_;
};

// In-memory object storage. Damaged downloads can be described by changing the
// stored bytes between runs.
class FakeBackend final : public StorageBackend
{
public:
    std::map<std::string, std::string> objects;

    Result<ObjectInfo> Stat(std::string_view key) override
    {
        const auto it = objects.find(std::string(key));
        if (it == objects.end())
            return Fail("not found");
        ObjectInfo info;
        info.size = it->second.size();
        info.etag = std::to_string(std::hash<std::string>{}(it->second));
        return info;
    }

    Result<void> ReadRange(std::string_view key, std::uint64_t offset,
                           std::span<std::byte> out) override
    {
        const auto it = objects.find(std::string(key));
        if (it == objects.end() || offset + out.size() > it->second.size())
            return Fail("range not found");
        const auto source =
            std::span(it->second).subspan(static_cast<std::size_t>(offset),
                                          out.size());
        std::transform(source.begin(), source.end(), out.begin(),
                       [](char c) {
                           return static_cast<std::byte>(
                               static_cast<unsigned char>(c));
                       });
        return {};
    }
};

// Wraps FakeBackend and records every range offset, so tests can prove a
// download restarted at zero instead of resuming.
class CountingBackend final : public StorageBackend
{
public:
    explicit CountingBackend(FakeBackend &inner) : inner_(inner) {}

    Result<ObjectInfo> Stat(std::string_view key) override
    {
        return inner_.Stat(key);
    }

    Result<void> ReadRange(std::string_view key, std::uint64_t offset,
                           std::span<std::byte> out) override
    {
        offsets_.push_back(offset);
        return inner_.ReadRange(key, offset, out);
    }

    [[nodiscard]] const std::vector<std::uint64_t> &Offsets() const
    {
        return offsets_;
    }

private:
    FakeBackend &inner_;
    std::vector<std::uint64_t> offsets_;
};

#ifdef BUCKET_ARCHIVE_ENABLED
// Cancels the run from inside the byte source, i.e. after some bytes were
// already produced. Used for cancellation mid-stream.
class CancelBackend final : public StorageBackend
{
public:
    CancelBackend(FakeBackend &inner, CancellationToken &token,
                  unsigned cancel_call)
        : inner_(inner), token_(token), cancel_call_(cancel_call)
    {
    }

    Result<ObjectInfo> Stat(std::string_view key) override
    {
        return inner_.Stat(key);
    }

    Result<void> ReadRange(std::string_view key, std::uint64_t offset,
                           std::span<std::byte> out) override
    {
        ++calls_;
        if (calls_ == cancel_call_)
            token_.RequestCancel();
        return inner_.ReadRange(key, offset, out);
    }

private:
    FakeBackend &inner_;
    CancellationToken &token_;
    unsigned cancel_call_;
    unsigned calls_ = 0;
};
#endif

// --------------------------------------------------------------- HTTP fakes

struct ServedResource
{
    std::string body;
    // HEAD is rejected with 403 but range GET works (Steam CDN behaviour).
    bool head_forbidden = false;
    // Every range request answers 416.
    bool always_416 = false;
    // A 206 body shorter than the requested range.
    bool short_range = false;
    // Ignore Range and answer 200 with the whole entity.
    bool ignore_range = false;
    // Every range request answers 404 (permanent).
    bool range_404 = false;
    // Consume this many range requests with 500 before serving normally.
    unsigned range_500 = 0;
    // 206 responses without a Content-Range header, but with a Content-Length.
    bool omit_content_range = false;
    bool content_length_206 = false;
};

std::optional<std::string> RequestHeader(const HttpRequest &request,
                                         std::string_view name)
{
    for (const HttpHeader &header : request.headers)
    {
        if (header.name == name)
            return header.value;
    }
    return std::nullopt;
}

std::uint64_t ParseU64(std::string_view text, bool &ok)
{
    ok = !text.empty();
    std::uint64_t value = 0;
    for (const char c : text)
    {
        if (c < '0' || c > '9')
        {
            ok = false;
            return 0;
        }
        value = value * 10 + static_cast<std::uint64_t>(c - '0');
    }
    return value;
}

// Serves fake files over FakeHttpTransport and delegates resolver pages to an
// optional callback. Handlers never touch the network.
class ScriptedHttp
{
public:
    explicit ScriptedHttp(FakeHttpTransport &http) : http_(http)
    {
        http_.handler = [this](const HttpRequest &request) {
            return Handle(request);
        };
    }

    ScriptedHttp(const ScriptedHttp &) = delete;
    ScriptedHttp &operator=(const ScriptedHttp &) = delete;

    std::map<std::string, ServedResource> resources;
    std::function<Result<HttpResponse>(const HttpRequest &)> pages;

    [[nodiscard]] std::size_t CountMethod(std::string_view method) const
    {
        std::size_t count = 0;
        for (const HttpRequest &request : http_.requests)
        {
            if (request.method == method)
                ++count;
        }
        return count;
    }

    [[nodiscard]] std::size_t CountUrl(std::string_view url) const
    {
        std::size_t count = 0;
        for (const HttpRequest &request : http_.requests)
        {
            if (request.url == url)
                ++count;
        }
        return count;
    }

    [[nodiscard]] std::size_t CountMethodUrl(std::string_view method,
                                             std::string_view url) const
    {
        std::size_t count = 0;
        for (const HttpRequest &request : http_.requests)
        {
            if (request.method == method && request.url == url)
                ++count;
        }
        return count;
    }

private:
    Result<HttpResponse> Handle(const HttpRequest &request)
    {
        const auto it = resources.find(request.url);
        if (it == resources.end())
        {
            if (pages)
                return pages(request);
            return Fail("unexpected request " + request.method + " " +
                        request.url);
        }
        ServedResource &resource = it->second;

        if (request.method == "HEAD")
        {
            if (resource.head_forbidden)
                return MakeHttpResponse(403, "forbidden");
            return MakeHttpResponse(
                200, "",
                {HttpHeader{"Content-Length",
                            std::to_string(resource.body.size())}});
        }
        if (request.method != "GET")
            return Fail("unexpected method " + request.method);

        if (resource.range_404)
            return MakeHttpResponse(404, "not found");
        if (resource.range_500 > 0)
        {
            --resource.range_500;
            return MakeHttpResponse(500, "temporary server error");
        }
        if (resource.always_416)
            return MakeHttpResponse(416, "");

        const auto range = RequestHeader(request, "Range");
        if (!range)
            return MakeHttpResponse(200, resource.body);
        if (range->rfind("bytes=", 0) != 0)
            return Fail("malformed Range header");
        const std::string spec = range->substr(6);
        const std::size_t dash = spec.find('-');
        if (dash == std::string::npos)
            return Fail("malformed Range header");
        bool first_ok = false;
        bool last_ok = false;
        const std::uint64_t first = ParseU64(spec.substr(0, dash), first_ok);
        const std::uint64_t last = ParseU64(spec.substr(dash + 1), last_ok);
        if (!first_ok || !last_ok || first > last)
            return Fail("malformed Range header");
        if (first >= resource.body.size())
            return MakeHttpResponse(416, "");
        if (resource.ignore_range)
            return MakeHttpResponse(200, resource.body);

        std::uint64_t length = std::min<std::uint64_t>(
            last - first + 1,
            static_cast<std::uint64_t>(resource.body.size()) - first);
        if (resource.short_range && length > 0)
            --length;
        const std::string body = resource.body.substr(
            static_cast<std::size_t>(first),
            static_cast<std::size_t>(length));
        std::vector<HttpHeader> headers;
        if (!resource.omit_content_range)
            headers.push_back(
                HttpHeader{"Content-Range",
                           "bytes " + std::to_string(first) + "-" +
                               std::to_string(first + length - 1) + "/" +
                               std::to_string(resource.body.size())});
        if (resource.content_length_206)
            headers.push_back(
                HttpHeader{"Content-Length", std::to_string(length)});
        return MakeHttpResponse(206, body, std::move(headers));
    }

    FakeHttpTransport &http_;
};

// --------------------------------------------------------------- fixtures

SyncConfig BaseConfig(const fs::path &root)
{
    SyncConfig config;
    config.storage.bucket = "b";
    config.options.root = root;
    config.options.download.chunk_size = 4;
    config.options.download.threads = 1;
    config.options.download.buffer_chunks = 2;
    config.options.download.verify_sha256 = true;
    config.options.download.retries = 2;
    config.options.download.retry_backoff_ms = 1;
    config.options.download.retry_backoff_max_ms = 1;
    config.options.download.retry_budget_seconds = 0;
    return config;
}

FetchPart MakePart(std::string url, std::string filename, std::uint64_t size,
                   bool size_known = true)
{
    FetchPart part;
    part.url = std::move(url);
    part.filename = std::move(filename);
    part.size = size;
    part.size_known = size_known;
    return part;
}

Result<void> RunDownloader(StorageBackend &backend, const SyncConfig &config,
                           ProgressTracker &progress,
                           const CancellationToken &token, bool forced,
                           RemoteResolver *resolver)
{
    ChunkedDownloader downloader(backend, config, progress, token, {}, forced,
                                 resolver, TestOwnership(config));
    return downloader.Run();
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

std::string SteamDetailJson(std::uint64_t id, std::string_view filename,
                            std::string_view url, std::string_view size,
                            std::string_view title)
{
    return R"({"publishedfileid":")" + std::to_string(id) +
           R"(","result":1,"filename":")" + std::string(filename) +
           R"(","file_url":")" + std::string(url) + R"(","file_size":")" +
           std::string(size) + R"(","title":")" + std::string(title) + R"("})";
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

// -------------------------------------------------------- HTTP / resolver

void TestHttpSizeHeadForbidden()
{
    TempDir root("head403");
    FakeHttpTransport http;
    ScriptedHttp server(http);
    const std::string url = "https://cdn.example.test/size.bin";
    ServedResource resource;
    resource.body = "0123456789";
    resource.head_forbidden = true;
    server.resources[url] = resource;

    FetchPart part;
    part.url = url;
    part.filename = "size.bin";
    HttpByteSource source(http, part);
    const auto size = source.Size();
    Check(size.has_value(), "head403: size resolves");
    if (size)
        Check(*size == 10, "head403: size from Content-Range");
    Check(server.CountMethod("HEAD") == 1, "head403: one HEAD");
    Check(server.CountMethod("GET") == 1, "head403: one range probe");
    if (http.requests.size() == 2)
    {
        Check(http.requests[0].method == "HEAD", "head403: HEAD first");
        Check(RequestHeader(http.requests[1], "Range").value_or("") ==
                  "bytes=0-0",
              "head403: range probe is bytes=0-0");
        Check(RequestHeader(http.requests[1], "Accept-Encoding").value_or("") ==
                  "identity",
              "head403: probe asks for identity encoding");
    }

    std::array<std::byte, 4> buffer{};
    const auto read = source.ReadRange(0, buffer);
    Check(read.has_value(), "head403: range read after the size probe");
    Check(std::string_view(reinterpret_cast<const char *>(buffer.data()),
                           buffer.size()) == "0123",
          "head403: range bytes");
}

// A 206 probe without a parsable Content-Range must not fall back to the
// probe body's Content-Length: that is 1 byte, not the entity size.
void TestHttpSizeProbeWithoutContentRange()
{
    TempDir root("size-probe");
    FakeHttpTransport http;
    ScriptedHttp server(http);
    const std::string url = "https://cdn.example.test/probe.bin";
    ServedResource resource;
    resource.body = "0123456789";
    resource.head_forbidden = true;
    resource.omit_content_range = true;
    resource.content_length_206 = true;
    server.resources[url] = resource;

    FetchPart part;
    part.url = url;
    part.size_known = false;
    HttpByteSource source(http, part);
    const auto size = source.Size();
    Check(!size.has_value(), "size-probe: missing Content-Range rejected");
    if (!size)
        CheckContains(size.error().message, "Content-Range",
                      "size-probe: error names Content-Range");
}

void TestHttpRangeFailures()
{
    {
        // A 206 body shorter than the requested range must not be accepted.
        FakeHttpTransport http;
        ScriptedHttp server(http);
        const std::string url = "https://cdn.example.test/short.bin";
        ServedResource resource;
        resource.body = "0123456789";
        resource.short_range = true;
        server.resources[url] = resource;

        FetchPart part;
        part.url = url;
        part.size = 10;
        part.size_known = true;
        HttpByteSource source(http, part);
        std::array<std::byte, 8> buffer{};
        const auto read = source.ReadRange(0, buffer);
        Check(!read.has_value(), "short206: short body rejected");
        if (!read)
            CheckContains(read.error().message, "short range body",
                          "short206: error names the short body");
    }

    {
        // A server that ignores Range is only usable for the first chunk.
        FakeHttpTransport http;
        ScriptedHttp server(http);
        const std::string url = "https://cdn.example.test/norange.bin";
        ServedResource resource;
        resource.body = "abcdefgh";
        resource.ignore_range = true;
        server.resources[url] = resource;

        FetchPart part;
        part.url = url;
        part.size = 8;
        part.size_known = true;
        HttpByteSource source(http, part);
        std::array<std::byte, 4> buffer{};
        const auto first = source.ReadRange(0, buffer);
        Check(first.has_value(), "ignore-range: offset 0 works");
        Check(std::string_view(reinterpret_cast<const char *>(buffer.data()),
                               buffer.size()) == "abcd",
              "ignore-range: offset 0 bytes");
        const auto second = source.ReadRange(4, buffer);
        Check(!second.has_value(), "ignore-range: offset 4 rejected");
        if (!second)
            CheckContains(second.error().message, "ignored Range",
                          "ignore-range: error mentions ignored Range");
    }

    {
        // 416 at EOF is success once the size is cached by the probe.
        FakeHttpTransport http;
        ScriptedHttp server(http);
        const std::string url = "https://cdn.example.test/eof.bin";
        ServedResource resource;
        resource.body = "0123456789";
        server.resources[url] = resource;

        FetchPart part;
        part.url = url;
        part.size_known = false;
        HttpByteSource source(http, part);
        const auto size = source.Size();
        Check(size.has_value() && *size == 10, "416 EOF: size cached");
        std::array<std::byte, 4> buffer{};
        const auto at_eof = source.ReadRange(10, buffer);
        Check(!at_eof.has_value(), "416 EOF: rejected (not an EOF marker)");
        if (!at_eof)
            CheckContains(at_eof.error().message, "416",
                          "416 EOF: error mentions 416");
    }

    {
        // A 416 below the cached size is a real failure (not an EOF marker).
        FakeHttpTransport http;
        ScriptedHttp server(http);
        const std::string url = "https://cdn.example.test/bad416.bin";
        ServedResource resource;
        resource.body = "0123456789";
        resource.always_416 = true;
        server.resources[url] = resource;

        FetchPart part;
        part.url = url;
        part.size_known = false;
        HttpByteSource source(http, part);
        const auto size = source.Size();
        Check(size.has_value() && *size == 10, "416 low: size cached");
        std::array<std::byte, 4> buffer{};
        const auto bad = source.ReadRange(0, buffer);
        Check(!bad.has_value(), "416 low: rejected below EOF");
        if (!bad)
            CheckContains(bad.error().message, "416",
                          "416 low: error mentions 416");
    }
}

void TestResolverRetry500()
{
    TempDir root("resolve500");
    const fs::path dir = root.path();
    const std::string page = "https://www.gamemaps.com/details/4242";
    const std::string cdn = "https://cdn.example.test/files/4242/map.zip";
    const std::string content = "MAPDATA!";

    FakeHttpTransport http;
    ScriptedHttp server(http);
    ServedResource resource;
    resource.body = content;
    server.resources[cdn] = resource;

    int page_calls = 0;
    server.pages = [&](const HttpRequest &request) -> Result<HttpResponse> {
        if (request.url != page)
            return Fail("unexpected page " + request.url);
        ++page_calls;
        if (page_calls == 1)
            // The body deliberately contains a permanent-looking word: the
            // retryable 5xx classification must scrub it.
            return MakeHttpResponse(500, "temporary not found");
        return MakeHttpResponse(
            200,
            "<html><a class=\"download\" href=\"" + cdn +
                "\">Download</a></html>",
            {}, page);
    };

    SyncConfig config = BaseConfig(dir);
    SyncEntry entry;
    entry.source = GamemapsUrl(page);
    entry.destination.path = "addons/map.bin";
    config.files = {entry};

    auto resolver = MakeRemoteResolver(http, RemoteConfig{});
    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    const auto result =
        RunDownloader(backend, config, progress, token, false, resolver.get());
    if (!result)
        std::cerr << "  resolve500 error: " << result.error().Format() << '\n';
    Check(result.has_value(), "resolve500: run succeeds");
    Check(page_calls == 2, "resolve500: resolver retried once");
    Check(ReadAll(dir / "addons/map.bin") == content,
          "resolve500: downloaded content");
}

void Run404Case(bool forced)
{
    const std::string tag = forced ? "resolve404-forced" : "resolve404";
    TempDir root(tag);
    const fs::path dir = root.path();
    const std::string page = "https://www.gamemaps.com/details/404";

    FakeHttpTransport http;
    ScriptedHttp server(http);
    int page_calls = 0;
    server.pages = [&](const HttpRequest &) -> Result<HttpResponse> {
        ++page_calls;
        return MakeHttpResponse(404, "missing item");
    };

    SyncConfig config = BaseConfig(dir);
    SyncEntry entry;
    entry.source = GamemapsUrl(page);
    entry.destination.path = "addons/missing.vpk";
    config.files = {entry};

    auto resolver = MakeRemoteResolver(http, RemoteConfig{});
    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    const auto result =
        RunDownloader(backend, config, progress, token, forced, resolver.get());
    Check(!result.has_value(), "resolve404: run fails");
    if (!result)
        CheckContains(result.error().message, "404",
                      "resolve404: error mentions 404");
    Check(page_calls == 1, "resolve404: permanent error is not retried");
    Check(http.requests.size() == 1 && http.requests[0].method == "GET",
          "resolve404: only the page request was sent");
    Check(!fs::exists(dir / "addons/missing.vpk"),
          "resolve404: no target written");
}

void TestResolver404Permanent()
{
    Run404Case(false);
    Run404Case(true);
}

void TestResolverMalformedJson()
{
    TempDir root("malformed");
    const fs::path dir = root.path();
    const std::string page =
        "https://steamcommunity.com/sharedfiles/filedetails/?id=555";

    FakeHttpTransport http;
    ScriptedHttp server(http);
    server.pages = [&](const HttpRequest &request) -> Result<HttpResponse> {
        if (Contains(request.url, "GetCollectionDetails"))
            return MakeHttpResponse(200, R"({"response":)");
        if (Contains(request.url, "GetPublishedFileDetails"))
            return MakeHttpResponse(200, "this is not json");
        return Fail("unexpected request " + request.url);
    };

    SyncConfig config = BaseConfig(dir);
    config.options.download.retries = 0;
    SyncEntry entry;
    entry.source = SteamUrl(page);
    entry.destination.path = "addons/bad.vpk";
    config.files = {entry};

    auto resolver = MakeRemoteResolver(http, RemoteConfig{});
    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    const auto result =
        RunDownloader(backend, config, progress, token, false, resolver.get());
    Check(!result.has_value(), "malformed: run fails");
    if (!result)
        CheckContains(result.error().message, "invalid JSON response",
                      "malformed: JSON error reported");
    Check(server.CountMethod("HEAD") == 0 && server.CountMethod("GET") == 0,
          "malformed: nothing downloaded");
    Check(!fs::exists(dir / "addons/bad.vpk"),
          "malformed: no target written");
}

void TestResolverMalformedShapes()
{
    const std::string page =
        "https://steamcommunity.com/sharedfiles/filedetails/?id=556";
    const std::vector<std::string> bad_collections = {
        "",
        "[]",
        "null",
        R"({"response":null})",
        R"({"response":{"result":1,"collectiondetails":{}}})",
    };
    for (const std::string &body : bad_collections)
    {
        FakeHttpTransport http;
        ScriptedHttp server(http);
        server.pages = [&](const HttpRequest &) -> Result<HttpResponse> {
            return MakeHttpResponse(200, body);
        };
        auto resolver = MakeRemoteResolver(http, RemoteConfig{});
        const auto plan = resolver->Resolve(SteamUrl(page), CancellationToken{});
        Check(!plan.has_value(),
              "malformed collection response is rejected: " + body);
    }

    const std::string collection = SteamCollectionJson(999, {{111, 1}});
    const std::vector<std::string> bad_details = {
        "",
        "[]",
        R"({"response":null})",
        R"({"response":{"result":1,"publishedfiledetails":{}}})",
        R"({"response":{"result":1,"publishedfiledetails":[]}})",
        R"({"response":{"result":1,"publishedfiledetails":[{"publishedfileid":"abc","file_url":"https://example.test/a.vpk","filename":"a.vpk"}]}})",
        R"({"response":{"result":1,"publishedfiledetails":[{"publishedfileid":111,"file_url":123,"filename":"a.vpk"}]}})",
        R"({"response":{"result":1,"publishedfiledetails":[{"publishedfileid":111,"file_url":"https://example.test/a.vpk"}]}})",
    };
    for (const std::string &body : bad_details)
    {
        FakeHttpTransport http;
        ScriptedHttp server(http);
        server.pages = [&](const HttpRequest &request) -> Result<HttpResponse> {
            if (Contains(request.url, "GetCollectionDetails"))
                return MakeHttpResponse(200, collection);
            return MakeHttpResponse(200, body);
        };
        auto resolver = MakeRemoteResolver(http, RemoteConfig{});
        const auto plan = resolver->Resolve(SteamUrl(page), CancellationToken{});
        Check(!plan.has_value(),
              "malformed details response is rejected: " + body);
    }
}

void TestResolverEmptyFileUrl()
{
    TempDir root("emptyurl");
    const fs::path dir = root.path();
    const std::string page =
        "https://steamcommunity.com/sharedfiles/filedetails/?id=777";

    FakeHttpTransport http;
    ScriptedHttp server(http);
    server.pages = [&](const HttpRequest &request) -> Result<HttpResponse> {
        if (Contains(request.url, "GetCollectionDetails"))
            return MakeHttpResponse(
                200,
                R"({"response":{"result":1,"resultcount":0,"collectiondetails":[]}})");
        if (Contains(request.url, "GetPublishedFileDetails"))
            return MakeHttpResponse(
                200, SteamDetailsJson({SteamDetailJson(777, "empty.vpk", "",
                                                       "4", "empty")}));
        return Fail("unexpected request " + request.url);
    };

    SyncConfig config = BaseConfig(dir);
    config.options.download.retries = 0;
    SyncEntry entry;
    entry.source = SteamUrl(page);
    entry.destination.path = "addons/empty.vpk";
    config.files = {entry};

    auto resolver = MakeRemoteResolver(http, RemoteConfig{});
    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    const auto result =
        RunDownloader(backend, config, progress, token, false, resolver.get());
    Check(!result.has_value(), "emptyurl: run fails");
    if (!result)
        CheckContains(result.error().message, "has no downloadable file",
                      "emptyurl: empty file_url reported");
    Check(!fs::exists(dir / "addons/empty.vpk"),
          "emptyurl: no target written");
}

void TestRemoteShaMismatch()
{
    const std::string content = "GOODDATA"; // 8 bytes, two 4-byte chunks
    const std::string wrong(64, '0');
    const std::string url = "https://cdn.example.test/sha.bin";

    {
        // Target absent: the bad part must never be published.
        TempDir root("shamiss");
        const fs::path dir = root.path();
        SyncConfig config = BaseConfig(dir);
        config.options.state_path = dir / "state.json";

        FakeHttpTransport http;
        ScriptedHttp server(http);
        ServedResource resource;
        resource.body = content;
        server.resources[url] = resource;

        FakeRemoteResolver resolver;
        resolver.transport = &http;
        resolver.handler = [&](const RemoteUrl &,
                               const CancellationToken &) -> Result<FetchPlan> {
            FetchPlan plan;
            plan.parts.push_back(
                MakePart(url, "sha.bin", content.size()));
            return plan;
        };

        SyncEntry entry;
        entry.source = GamemapsUrl("https://www.gamemaps.com/details/1");
        entry.destination.path = "addons/sha.bin";
        entry.sha256 = wrong;
        config.files = {entry};

        FakeBackend backend;
        ProgressTracker progress;
        CancellationToken token;
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, &resolver);
        Check(!result.has_value(), "shamiss: run fails");
        if (!result)
            CheckContains(result.error().message, "sha256 mismatch",
                          "shamiss: mismatch reported");
        Check(!fs::exists(dir / "addons/sha.bin"),
              "shamiss: target not published");
        Check(server.CountMethodUrl("GET", url) == 2,
              "shamiss: one download pass only");
    }

    {
        // Existing target: a corrupt remote part must not replace it.
        TempDir root("shamiss-existing");
        const fs::path dir = root.path();
        SyncConfig config = BaseConfig(dir);
        config.options.state_path = dir / "state.json";

        FakeHttpTransport http;
        ScriptedHttp server(http);
        ServedResource resource;
        resource.body = content;
        server.resources[url] = resource;

        FakeRemoteResolver resolver;
        resolver.transport = &http;
        resolver.handler = [&](const RemoteUrl &,
                               const CancellationToken &) -> Result<FetchPlan> {
            FetchPlan plan;
            plan.parts.push_back(
                MakePart(url, "sha.bin", content.size()));
            return plan;
        };

        SyncEntry entry;
        entry.source = GamemapsUrl("https://www.gamemaps.com/details/2");
        entry.destination.path = "addons/sha.bin";
        entry.sha256 = wrong;
        config.files = {entry};

        fs::create_directories(dir / "addons");
        Check(WriteAll(dir / "addons/sha.bin", "OLDDATA"),
              "shamiss-existing: seed target");

        FakeBackend backend;
        ProgressTracker progress;
        CancellationToken token;
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, &resolver);
        Check(!result.has_value(), "shamiss-existing: run fails");
        Check(ReadAll(dir / "addons/sha.bin") == "OLDDATA",
              "shamiss-existing: old target preserved");
    }

    {
        // Forced runs do not loop on a verified checksum failure.
        TempDir root("shamiss-forced");
        const fs::path dir = root.path();
        SyncConfig config = BaseConfig(dir);
        config.options.state_path = dir / "state.json";

        FakeHttpTransport http;
        ScriptedHttp server(http);
        ServedResource resource;
        resource.body = content;
        server.resources[url] = resource;

        FakeRemoteResolver resolver;
        resolver.transport = &http;
        resolver.handler = [&](const RemoteUrl &,
                               const CancellationToken &) -> Result<FetchPlan> {
            FetchPlan plan;
            plan.parts.push_back(
                MakePart(url, "sha.bin", content.size()));
            return plan;
        };

        SyncEntry entry;
        entry.source = GamemapsUrl("https://www.gamemaps.com/details/3");
        entry.destination.path = "addons/sha.bin";
        entry.sha256 = wrong;
        config.files = {entry};

        FakeBackend backend;
        ProgressTracker progress;
        CancellationToken token;
        const auto result = RunDownloader(backend, config, progress, token,
                                          true, &resolver);
        Check(!result.has_value(), "shamiss-forced: run fails");
        Check(server.CountMethodUrl("GET", url) == 2,
              "shamiss-forced: no full re-download loop");
        Check(!fs::exists(dir / "addons/sha.bin"),
              "shamiss-forced: target not published");
    }
}

void TestRemoteChunkErrorClassification()
{
    const std::string url = "https://cdn.example.test/chunk.bin";
    const std::string content = "ABCD";

    {
        // A single retryable 500 is retried and the run succeeds.
        TempDir root("chunk-retry");
        const fs::path dir = root.path();
        SyncConfig config = BaseConfig(dir);

        FakeHttpTransport http;
        ScriptedHttp server(http);
        ServedResource resource;
        resource.body = content;
        resource.range_500 = 1;
        server.resources[url] = resource;

        FakeRemoteResolver resolver;
        resolver.transport = &http;
        resolver.handler = [&](const RemoteUrl &,
                               const CancellationToken &) -> Result<FetchPlan> {
            FetchPlan plan;
            plan.parts.push_back(
                MakePart(url, "chunk.bin", content.size()));
            return plan;
        };

        SyncEntry entry;
        entry.source = GamemapsUrl("https://www.gamemaps.com/details/4");
        entry.destination.path = "addons/chunk.bin";
        config.files = {entry};

        FakeBackend backend;
        ProgressTracker progress;
        CancellationToken token;
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, &resolver);
        Check(result.has_value(), "chunk-retry: retryable 500 recovers");
        Check(ReadAll(dir / "addons/chunk.bin") == content,
              "chunk-retry: content after retry");
        Check(server.CountMethodUrl("GET", url) == 2,
              "chunk-retry: one retry");
    }

    {
        // Retryable errors exhaust the budget and keep the partial for resume.
        TempDir root("chunk-exhaust");
        const fs::path dir = root.path();
        SyncConfig config = BaseConfig(dir);
        config.options.download.retries = 2;

        FakeHttpTransport http;
        ScriptedHttp server(http);
        ServedResource resource;
        resource.body = content;
        resource.range_500 = 1000;
        server.resources[url] = resource;

        FakeRemoteResolver resolver;
        resolver.transport = &http;
        resolver.handler = [&](const RemoteUrl &,
                               const CancellationToken &) -> Result<FetchPlan> {
            FetchPlan plan;
            plan.parts.push_back(
                MakePart(url, "chunk.bin", content.size()));
            return plan;
        };

        SyncEntry entry;
        entry.source = GamemapsUrl("https://www.gamemaps.com/details/5");
        entry.destination.path = "addons/chunk.bin";
        config.files = {entry};

        FakeBackend backend;
        ProgressTracker progress;
        CancellationToken token;
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, &resolver);
        Check(!result.has_value(), "chunk-exhaust: run fails");
        if (!result)
            CheckContains(result.error().message, "chunk(s) failed",
                          "chunk-exhaust: exhausted chunks reported");
        Check(server.CountMethodUrl("GET", url) == 3,
              "chunk-exhaust: retries+1 attempts");
        Check(!fs::exists(dir / "addons/chunk.bin"),
              "chunk-exhaust: target not published");
        Check(fs::exists(dir / "addons/chunk.bin.part"),
              "chunk-exhaust: partial kept for resume");
    }

    {
        // Permanent errors abort immediately, even with retries left.
        TempDir root("chunk-permanent");
        const fs::path dir = root.path();
        SyncConfig config = BaseConfig(dir);
        config.options.download.retries = 2;

        FakeHttpTransport http;
        ScriptedHttp server(http);
        ServedResource resource;
        resource.body = content;
        resource.range_404 = true;
        server.resources[url] = resource;

        FakeRemoteResolver resolver;
        resolver.transport = &http;
        resolver.handler = [&](const RemoteUrl &,
                               const CancellationToken &) -> Result<FetchPlan> {
            FetchPlan plan;
            plan.parts.push_back(
                MakePart(url, "chunk.bin", content.size()));
            return plan;
        };

        SyncEntry entry;
        entry.source = GamemapsUrl("https://www.gamemaps.com/details/6");
        entry.destination.path = "addons/chunk.bin";
        config.files = {entry};

        FakeBackend backend;
        ProgressTracker progress;
        CancellationToken token;
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, &resolver);
        Check(!result.has_value(), "chunk-permanent: run fails");
        if (!result)
        {
            CheckContains(result.error().message, "unrecoverable",
                          "chunk-permanent: classified unrecoverable");
            CheckContains(result.error().message, "404",
                          "chunk-permanent: error mentions 404");
        }
        Check(server.CountMethodUrl("GET", url) == 1,
              "chunk-permanent: no retry");
        Check(!fs::exists(dir / "addons/chunk.bin"),
              "chunk-permanent: target not published");
    }
}

void TestRemoteCollectionPartialFailure()
{
    TempDir root("collection-partial");
    const fs::path dir = root.path();
    const std::string page = "https://www.gamemaps.com/details/77";
    const std::string first_url = "https://cdn.example.test/c1.bin";
    const std::string second_url = "https://cdn.example.test/c2.bin";
    const std::string first = "AAAA";
    const std::string second = "BBBB";

    FakeHttpTransport http;
    ScriptedHttp server(http);
    ServedResource first_resource;
    first_resource.body = first;
    server.resources[first_url] = first_resource;
    ServedResource second_resource;
    second_resource.body = second;
    second_resource.range_404 = true;
    server.resources[second_url] = second_resource;

    FakeRemoteResolver resolver;
    resolver.transport = &http;
    resolver.handler = [&](const RemoteUrl &,
                           const CancellationToken &) -> Result<FetchPlan> {
        FetchPlan plan;
        plan.parts.push_back(MakePart(first_url, "c1.bin", first.size()));
        plan.parts.push_back(MakePart(second_url, "c2.bin", second.size()));
        return plan;
    };

    SyncConfig config = BaseConfig(dir);
    config.options.state_path = dir / "state.json";
    SyncEntry entry;
    entry.source = GamemapsUrl(page);
    entry.destination.path = "addons/shared";
    entry.destination.kind = DestinationKind::Directory;
    config.files = {entry};

    FakeBackend backend;
    {
        ProgressTracker progress;
        CancellationToken token;
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, &resolver);
        Check(!result.has_value(), "collection-partial: first run fails");
    }
    Check(ReadAll(dir / "addons/shared/c1.bin") == first,
          "collection-partial: part 1 committed");
    Check(!fs::exists(dir / "addons/shared/c2.bin"),
          "collection-partial: part 2 absent");

    // Repair the failing part and rerun: part 1 must be skipped, part 2 fetched.
    server.resources[second_url].range_404 = false;
    const std::size_t first_gets_before = server.CountMethodUrl("GET", first_url);
    {
        ProgressTracker progress;
        CancellationToken token;
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, &resolver);
        Check(result.has_value(), "collection-partial: rerun succeeds");
        Check(ReadAll(dir / "addons/shared/c1.bin") == first,
              "collection-partial: part 1 unchanged after rerun");
        Check(ReadAll(dir / "addons/shared/c2.bin") == second,
              "collection-partial: part 2 published after rerun");
        Check(server.CountMethodUrl("GET", first_url) == first_gets_before,
              "collection-partial: committed part 1 not re-read");
    }
}

void TestSteamDuplicateFilenames()
{
    TempDir root("steam-dups");
    const fs::path dir = root.path();
    const std::string page =
        "https://steamcommunity.com/sharedfiles/filedetails/?id=999";
    const std::string first_url = "https://cdn.example.test/dup-a.vpk";
    const std::string second_url = "https://cdn.example.test/dup-b.vpk";

    FakeHttpTransport http;
    ScriptedHttp server(http);
    ServedResource first_resource;
    first_resource.body = "AAAA";
    server.resources[first_url] = first_resource;
    ServedResource second_resource;
    second_resource.body = "BBBB";
    server.resources[second_url] = second_resource;
    server.pages = [&](const HttpRequest &request) -> Result<HttpResponse> {
        if (Contains(request.url, "GetCollectionDetails"))
            return MakeHttpResponse(
                200, SteamCollectionJson(999, {{111, 1}, {222, 2}}));
        if (Contains(request.url, "GetPublishedFileDetails"))
            return MakeHttpResponse(
                200,
                SteamDetailsJson(
                    {SteamDetailJson(111, "same.bin", first_url, "4", "one"),
                     SteamDetailJson(222, "same.bin", second_url, "4",
                                     "two")}));
        return Fail("unexpected request " + request.url);
    };

    auto resolver = MakeRemoteResolver(http, RemoteConfig{});
    const RemoteUrl url = SteamUrl(page);
    const auto plan = resolver->Resolve(url, CancellationToken{});
    Check(plan.has_value(), "steam-dups: plan resolves");
    if (plan && plan->parts.size() == 2)
    {
        Check(plan->parts[0].filename == "same.bin",
              "steam-dups: first filename kept");
        Check(plan->parts[1].filename == "same-2.bin",
              "steam-dups: duplicate filename suffixed");
    }
    else
    {
        Check(false, "steam-dups: two parts resolved");
    }

    SyncConfig config = BaseConfig(dir);
    SyncEntry entry;
    entry.source = url;
    entry.destination.path = "addons/dups";
    entry.destination.kind = DestinationKind::Directory;
    config.files = {entry};

    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    const auto result =
        RunDownloader(backend, config, progress, token, false, resolver.get());
    if (!result)
        std::cerr << "  steam-dups error: " << result.error().Format() << '\n';
    Check(result.has_value(), "steam-dups: download succeeds");
    Check(ReadAll(dir / "addons/dups/same.bin") == "AAAA",
          "steam-dups: first child content");
    Check(ReadAll(dir / "addons/dups/same-2.bin") == "BBBB",
          "steam-dups: second child content");
}

// Two different raw names can sanitize to the same path component. Filenames
// are sanitized in MakeSteamPart before DeduplicateFilenames runs, so the
// suffix keeps the collection downloadable instead of tripping the
// downloader's duplicate-target guard.
void TestSteamSanitizedFilenameCollision()
{
    TempDir root("steam-sanitize-collision");
    const fs::path dir = root.path();
    const std::string page =
        "https://steamcommunity.com/sharedfiles/filedetails/?id=888";
    const std::string first_url = "https://cdn.example.test/a.bin";
    const std::string second_url = "https://cdn.example.test/b.bin";

    FakeHttpTransport http;
    ScriptedHttp server(http);
    ServedResource first_resource;
    first_resource.body = "AAAA";
    server.resources[first_url] = first_resource;
    ServedResource second_resource;
    second_resource.body = "BBBB";
    server.resources[second_url] = second_resource;
    server.pages = [&](const HttpRequest &request) -> Result<HttpResponse> {
        if (Contains(request.url, "GetCollectionDetails"))
            return MakeHttpResponse(
                200, SteamCollectionJson(888, {{111, 1}, {222, 2}}));
        if (Contains(request.url, "GetPublishedFileDetails"))
            return MakeHttpResponse(
                200,
                SteamDetailsJson(
                    {SteamDetailJson(111, "a:b.bin", first_url, "4", "one"),
                     SteamDetailJson(222, "a*b.bin", second_url, "4",
                                     "two")}));
        return Fail("unexpected request " + request.url);
    };

    auto resolver = MakeRemoteResolver(http, RemoteConfig{});
    const auto plan =
        resolver->Resolve(SteamUrl(page), CancellationToken{});
    Check(plan.has_value() && plan->parts.size() == 2,
          "steam-collision: plan resolves two parts");
    if (plan && plan->parts.size() == 2)
    {
        Check(plan->parts[0].filename == "a_b.bin",
              "steam-collision: sanitised first name");
        Check(plan->parts[1].filename == "a_b-2.bin",
              "steam-collision: sanitised name deduplicated");
    }

    SyncConfig config = BaseConfig(dir);
    SyncEntry entry;
    entry.source = SteamUrl(page);
    entry.destination.path = "addons/collide";
    entry.destination.kind = DestinationKind::Directory;
    config.files = {entry};

    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    const auto result =
        RunDownloader(backend, config, progress, token, false, resolver.get());
    Check(result.has_value(), "steam-collision: download succeeds");
    Check(ReadAll(dir / "addons/collide/a_b.bin") == "AAAA",
          "steam-collision: first content");
    Check(ReadAll(dir / "addons/collide/a_b-2.bin") == "BBBB",
          "steam-collision: second content");
}

void TestDuplicateTargetEntries()
{
    TempDir root("dup-target");
    const fs::path dir = root.path();
    FakeBackend backend;
    backend.objects["a.bin"] = "AAAA";
    backend.objects["b.bin"] = "BBBB";

    SyncConfig config = BaseConfig(dir);
    SyncEntry first;
    first.source = ObjectKey{"a.bin"};
    first.destination.path = "addons/same.bin";
    SyncEntry second;
    second.source = ObjectKey{"b.bin"};
    second.destination.path = "addons/same.bin";
    config.files = {first, second};

    ProgressTracker progress;
    CancellationToken token;
    ChunkedDownloader downloader(backend, config, progress, token, {}, false,
                                 nullptr, TestOwnership(config));
    const auto result = downloader.Run();
    Check(!result.has_value(), "dup-target: run fails");
    if (!result)
        CheckContains(result.error().message, "duplicate target",
                      "dup-target: duplicate target error");
    Check(!fs::exists(dir / "addons/same.bin"),
          "dup-target: no target written");
    Check(!fs::exists(dir / "addons/same.bin.part"),
          "dup-target: no partial written");
    Check(progress.Snapshot().state == SyncState::Idle,
          "dup-target: progress never started");
}

void TestCancellation()
{
    {
        // Cancelled before planning: the resolver must not run.
        TempDir root("cancel-before");
        const fs::path dir = root.path();
        SyncConfig config = BaseConfig(dir);
        FakeHttpTransport http;
        FakeRemoteResolver resolver;
        resolver.transport = &http;
        bool called = false;
        resolver.handler = [&](const RemoteUrl &,
                               const CancellationToken &) -> Result<FetchPlan> {
            called = true;
            return Fail("must not resolve after cancel");
        };
        SyncEntry entry;
        entry.source = GamemapsUrl("https://www.gamemaps.com/details/8");
        entry.destination.path = "addons/cancel.bin";
        config.files = {entry};

        FakeBackend backend;
        ProgressTracker progress;
        CancellationToken token;
        token.RequestCancel();
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, &resolver);
        Check(!result.has_value(), "cancel-before: run fails");
        if (!result)
            Check(result.error().message == "cancelled",
                  "cancel-before: cancelled error");
        Check(!called, "cancel-before: resolver not called");
        Check(!fs::exists(dir / "addons/cancel.bin"),
              "cancel-before: no target");
    }

    {
        // Cancelled from inside the resolver while a retry is pending.
        TempDir root("cancel-during");
        const fs::path dir = root.path();
        SyncConfig config = BaseConfig(dir);

        FakeHttpTransport http;
        FakeRemoteResolver resolver;
        resolver.transport = &http;
        ProgressTracker progress;
        CancellationToken token;
        resolver.handler = [&](const RemoteUrl &,
                               const CancellationToken &) -> Result<FetchPlan> {
            token.RequestCancel();
            return Fail("timeout");
        };
        SyncEntry entry;
        entry.source = GamemapsUrl("https://www.gamemaps.com/details/9");
        entry.destination.path = "addons/cancel.bin";
        config.files = {entry};

        FakeBackend backend;
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, &resolver);
        Check(!result.has_value(), "cancel-during: run fails");
        if (!result)
            Check(result.error().message == "cancelled",
                  "cancel-during: cancelled error");
        Check(resolver.requests.size() == 1,
              "cancel-during: one resolve attempt");
        Check(!fs::exists(dir / "addons/cancel.bin"),
              "cancel-during: no target");
    }
}

// --------------------------------------------------------------- archives

#ifdef BUCKET_ARCHIVE_ENABLED

struct TarEntrySpec
{
    std::string name;
    std::string body;
    bool symlink = false;
    std::string link_target;
};

std::string ArchiveErrorText(struct archive *a)
{
    const char *message = archive_error_string(a);
    return message ? message : "unknown libarchive error";
}

bool WriteTarArchive(const fs::path &path, bool zstd,
                     const std::vector<TarEntrySpec> &entries)
{
    struct archive *a = archive_write_new();
    if (a == nullptr)
        return false;
    bool ok = archive_write_set_format_pax_restricted(a) == ARCHIVE_OK;
    if (ok)
    {
        const int filter = zstd ? archive_write_add_filter_zstd(a)
                                : archive_write_add_filter_gzip(a);
        ok = filter == ARCHIVE_OK;
    }
    if (!ok)
    {
        std::cerr << "archive write setup: " << ArchiveErrorText(a) << '\n';
        archive_write_free(a);
        return false;
    }
    const std::string name = path.string();
    if (archive_write_open_filename(a, name.c_str()) != ARCHIVE_OK)
    {
        std::cerr << "archive open " << name << ": " << ArchiveErrorText(a)
                  << '\n';
        archive_write_free(a);
        return false;
    }

    for (const TarEntrySpec &spec : entries)
    {
        struct archive_entry *entry = archive_entry_new();
        archive_entry_set_pathname(entry, spec.name.c_str());
        archive_entry_set_perm(entry, 0644);
        if (spec.symlink)
        {
            archive_entry_set_filetype(entry, AE_IFLNK);
            archive_entry_set_size(entry, 0);
            archive_entry_set_symlink(entry, spec.link_target.c_str());
        }
        else
        {
            archive_entry_set_filetype(entry, AE_IFREG);
            archive_entry_set_size(
                entry, static_cast<la_int64_t>(spec.body.size()));
        }
        ok = archive_write_header(a, entry) == ARCHIVE_OK;
        if (ok && !spec.symlink)
        {
            const la_ssize_t written = archive_write_data(
                a, spec.body.data(), spec.body.size());
            ok = written == static_cast<la_ssize_t>(spec.body.size());
        }
        if (!ok)
            std::cerr << "archive write " << spec.name << ": "
                      << ArchiveErrorText(a) << '\n';
        archive_entry_free(entry);
        if (!ok)
            break;
    }
    archive_write_close(a);
    archive_write_free(a);
    return ok;
}

void TestArchiveTruncatedStream()
{
    TempDir root("archive-truncated");
    const fs::path dir = root.path();
    const std::string payload = RandomBytes(200 * 1024);
    const fs::path archive_path = dir / "trunc.tar.zst";
    Check(WriteTarArchive(archive_path, true, {{"dir/hello.txt", payload, false, ""}}),
          "truncated: build tar.zst");
    const std::string bytes = ReadAll(archive_path);
    const std::string truncated = bytes.substr(0, bytes.size() * 3 / 10);
    Check(!truncated.empty() && truncated.size() < bytes.size(),
          "truncated: fixture is truncated");

    FakeBackend backend;
    backend.objects["packs/trunc.tar.zst"] = truncated;
    SyncConfig config = BaseConfig(dir);
    config.options.download.chunk_size = 4096;
    config.options.download.buffer_chunks = 1;
    config.options.download.verify_sha256 = false;
    SyncEntry entry;
    entry.source = ObjectKey{"packs/trunc.tar.zst"};
    entry.destination.path = "addons/trunc";
    entry.destination.kind = DestinationKind::Directory;
    entry.extract = ExtractMode::Stream;
    config.files = {entry};

    const fs::path target = dir / "addons/trunc";
    fs::create_directories(target);
    Check(WriteAll(target / "keep.txt", "keep"), "truncated: seed target");
    const fs::path staging = dir / "addons/trunc.extract.tmp";

    FakeBackend reader;
    reader.objects = backend.objects;
    ProgressTracker progress;
    CancellationToken token;
    const auto result = RunDownloader(reader, config, progress, token, false,
                                      nullptr);
    Check(!result.has_value(), "truncated: run fails");
    if (!result)
        Check(!result.error().message.empty(),
              "truncated: extraction error reported");
    Check(ReadAll(target / "keep.txt") == "keep",
          "truncated: target untouched");
    Check(!fs::exists(target / "dir/hello.txt"),
          "truncated: no partial entry published");
    Check(!fs::exists(staging), "truncated: staging cleaned");
}

void TestArchiveCorruptAfter()
{
    TempDir root("archive-corrupt");
    const fs::path dir = root.path();
    TempDir scratch("archive-corrupt-src");
    const fs::path source = scratch.path() / "corrupt.tar.gz";
    Check(WriteTarArchive(source, false,
                          {{"hello.txt", RandomBytes(64 * 1024), false, ""}}),
          "corrupt: build source tar.gz");
    const std::string complete = ReadAll(source);
    // A truncated download is the canonical "corrupt after download" case:
    // every byte is served, but the archive itself is incomplete.
    FakeBackend backend;
    backend.objects["packs/corrupt.tar.gz"] =
        complete.substr(0, complete.size() * 4 / 10);

    SyncConfig config = BaseConfig(dir);
    config.options.download.chunk_size = 8;
    config.options.download.buffer_chunks = 1;
    config.options.download.verify_sha256 = false;
    SyncEntry entry;
    entry.source = ObjectKey{"packs/corrupt.tar.gz"};
    entry.destination.path = "addons/corrupt";
    entry.destination.kind = DestinationKind::Directory;
    entry.extract = ExtractMode::After;
    config.files = {entry};

    const fs::path target = dir / "addons/corrupt";
    fs::create_directories(target);
    Check(WriteAll(target / "keep.txt", "keep"), "corrupt: seed target");
    const fs::path staging = dir / "addons/corrupt.extract.tmp";
    const fs::path archive_temp = fs::path(staging.string() + ".part");
    const fs::path archive_meta = fs::path(archive_temp.string() + ".meta");

    ProgressTracker progress;
    CancellationToken token;
    const auto result =
        RunDownloader(backend, config, progress, token, false, nullptr);
    Check(!result.has_value(), "corrupt: run fails");
    Check(ReadAll(target / "keep.txt") == "keep",
          "corrupt: target untouched");
    Check(!fs::exists(target / "hello.txt"),
          "corrupt: nothing extracted into target");
    Check(!fs::exists(target / "data"),
          "corrupt: no raw fallback file published");
    Check(!fs::exists(staging), "corrupt: staging cleaned");
    Check(!fs::exists(archive_temp), "corrupt: .part removed");
    Check(!fs::exists(archive_meta), "corrupt: .part.meta removed");
}

// Existing target: the downloader builds a merged tree (hardlinks for the
// unrelated files) and atomically exchanges it with the target, so unrelated
// files survive and a failure before the exchange leaves the old target intact.
void TestArchiveExistingTargetMerge()
{
    TempDir root("archive-merge");
    const fs::path dir = root.path();
    TempDir scratch("archive-merge-src");
    const fs::path source = scratch.path() / "merge.tar.gz";
    Check(WriteTarArchive(source, false,
                          {{"hello.txt", "hello", false, ""}}),
          "merge: build tar.gz");
    FakeBackend backend;
    backend.objects["packs/merge.tar.gz"] = ReadAll(source);

    SyncConfig config = BaseConfig(dir);
    config.options.download.chunk_size = 1024;
    config.options.download.buffer_chunks = 1;
    config.options.download.verify_sha256 = false;
    SyncEntry entry;
    entry.source = ObjectKey{"packs/merge.tar.gz"};
    entry.destination.path = "addons/merge";
    entry.destination.kind = DestinationKind::Directory;
    entry.extract = ExtractMode::After;
    config.files = {entry};

    const fs::path target = dir / "addons/merge";
    fs::create_directories(target);
    Check(WriteAll(target / "keep.txt", "keep"), "merge: seed target");

    ProgressTracker progress;
    CancellationToken token;
    const auto result =
        RunDownloader(backend, config, progress, token, false, nullptr);
    Check(result.has_value(), "merge: run succeeds");
    Check(ReadAll(target / "keep.txt") == "keep",
          "merge: unrelated file kept");
    Check(ReadAll(target / "hello.txt") == "hello",
          "merge: new entry added");
}

// A corrupt .tar.gz must fail extraction, not publish a raw-format "data" file:
// raw format support is enabled only for bare .zst/.gz streams.
void TestArchiveGarbageRawFallback()
{
    TempDir root("archive-garbage");
    const fs::path dir = root.path();
    const std::string garbage = "this is definitely not a gzip or tar stream";
    FakeBackend backend;
    backend.objects["packs/garbage.tar.gz"] = garbage;

    SyncConfig config = BaseConfig(dir);
    config.options.download.chunk_size = 8;
    config.options.download.buffer_chunks = 1;
    config.options.download.verify_sha256 = false;
    SyncEntry entry;
    entry.source = ObjectKey{"packs/garbage.tar.gz"};
    entry.destination.path = "addons/garbage";
    entry.destination.kind = DestinationKind::Directory;
    entry.extract = ExtractMode::After;
    config.files = {entry};

    const fs::path target = dir / "addons/garbage";
    const fs::path staging = dir / "addons/garbage.extract.tmp";
    const fs::path archive_temp = fs::path(staging.string() + ".part");
    const fs::path archive_meta = fs::path(archive_temp.string() + ".meta");

    ProgressTracker progress;
    CancellationToken token;
    const auto result =
        RunDownloader(backend, config, progress, token, false, nullptr);
    Check(!result.has_value(),
          "garbage: a non-archive .tar.gz is rejected");
    Check(!fs::exists(target), "garbage: target not published");
    Check(!fs::exists(target / "data"), "garbage: no raw data file");
    Check(!fs::exists(archive_temp), "garbage: temp archive removed");
    Check(!fs::exists(archive_meta), "garbage: meta removed");
}

void TestArchiveResumeIdentity()
{
    const std::string payload = RandomBytes(128 * 1024);
    const std::string key = "packs/resume.tar.gz";
    TempDir scratch("resume-src");
    const fs::path archive_path = scratch.path() / "resume.tar.gz";
    Check(WriteTarArchive(archive_path, false, {{"resume.txt", payload, false, ""}}),
          "resume: build tar.gz");
    const std::string archive_bytes = ReadAll(archive_path);
    Check(archive_bytes.size() > 8192, "resume: fixture large enough");

    const std::string source_identity =
        "etag:" + std::to_string(std::hash<std::string>{}(archive_bytes));
    auto run_case = [&](std::string_view tag, const std::string &seed,
                        bool write_meta, std::string_view meta_label,
                        std::uint64_t meta_size,
                        std::string_view meta_identity, bool bad_sha,
                        bool expect_success, std::uint64_t expected_first,
                        bool check_content) {
        TempDir root(tag);
        const fs::path dir = root.path();
        FakeBackend inner;
        inner.objects[key] = archive_bytes;
        CountingBackend backend(inner);

        SyncConfig config = BaseConfig(dir);
        config.options.download.chunk_size = 1024;
        config.options.download.buffer_chunks = 1;
        config.options.download.verify_sha256 = true;
        SyncEntry entry;
        entry.source = ObjectKey{key};
        entry.destination.path = "addons/resumed";
        entry.destination.kind = DestinationKind::Directory;
        entry.extract = ExtractMode::After;
        if (bad_sha)
            entry.sha256 = std::string(64, '0');
        config.files = {entry};

        fs::create_directories(dir / "addons");
        const fs::path staging = dir / "addons/resumed.extract.tmp";
        const fs::path archive_temp = fs::path(staging.string() + ".part");
        const fs::path archive_meta = fs::path(archive_temp.string() + ".meta");
        if (!seed.empty())
            Check(WriteAll(archive_temp, seed), "resume: seed .part");
        if (write_meta)
            Check(WriteAll(archive_meta,
                           std::string(meta_label) + "\n" +
                               std::to_string(meta_size) + "\n" +
                               std::string(meta_identity) + "\n"),
                  "resume: seed .part.meta");

        ProgressTracker progress;
        CancellationToken token;
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, nullptr);
        if (result.has_value() != expect_success)
            std::cerr << "  resume " << tag << " error: "
                      << (result ? "unexpected success"
                                 : result.error().Format())
                      << '\n';
        Check(result.has_value() == expect_success,
              std::string("resume ") + std::string(tag) + ": outcome");
        if (result && expect_success)
        {
            if (check_content)
                Check(ReadAll(dir / "addons/resumed/resume.txt") == payload,
                      std::string("resume ") + std::string(tag) + ": content");
            else
                Check(fs::is_directory(dir / "addons/resumed") &&
                          !fs::is_empty(dir / "addons/resumed"),
                      std::string("resume ") + std::string(tag) +
                          ": expected a published tree");
        }
        if (!backend.Offsets().empty())
            Check(backend.Offsets().front() == expected_first,
                  std::string("resume ") + std::string(tag) + ": first offset");
        else
            Check(expected_first == 0,
                  std::string("resume ") + std::string(tag) + ": no reads");
        Check(!fs::exists(staging),
              std::string("resume ") + std::string(tag) + ": staging gone");
        Check(!fs::exists(archive_temp),
              std::string("resume ") + std::string(tag) + ": .part gone");
        Check(!fs::exists(archive_meta),
              std::string("resume ") + std::string(tag) + ": .part.meta gone");
    };

    // A different label in .part.meta invalidates the resume: restart at 0
    // instead of appending to foreign bytes.
    run_case("meta-mismatch", archive_bytes.substr(0, 5000), true,
             "packs/other.tar.gz", archive_bytes.size(), source_identity, false,
             true, 0, true);
    // A .part without a sidecar has no identity: restart at 0.
    run_case("no-meta", archive_bytes.substr(0, 7000), false, "", 0, "", false,
             true, 0, true);
    // A .part longer than the source cannot be a prefix: restart at 0.
    run_case("too-long", archive_bytes + "JUNK", true, key,
             archive_bytes.size(), source_identity, false, true, 0, true);
    // Correct identity and size: resume from the stored byte count.
    run_case("valid-prefix", archive_bytes.substr(0, 4096), true, key,
             archive_bytes.size(), source_identity, false, true, 4096, true);
    // A source whose identity (etag) changed at the same size must not resume
    // stale bytes: the sidecar mismatch forces a clean restart.
    run_case("foreign-prefix", std::string(4096, '\0'), true, key,
             archive_bytes.size(), "stale-etag", false, true, 0, true);
    // A verified checksum failure discards the temporary archive.
    run_case("sha-mismatch", "", false, "", 0, "", true, false, 0, false);
}

void TestArchiveShaMismatchRemovesTemp()
{
    TempDir root("archive-sha");
    const fs::path dir = root.path();
    TempDir scratch("archive-sha-src");
    const fs::path archive_path = scratch.path() / "sha.tar.gz";
    Check(WriteTarArchive(archive_path, false, {{"hello.txt", "hello", false, ""}}),
          "archive-sha: build tar.gz");
    FakeBackend backend;
    backend.objects["packs/sha.tar.gz"] = ReadAll(archive_path);

    SyncConfig config = BaseConfig(dir);
    config.options.download.chunk_size = 1024;
    config.options.download.buffer_chunks = 1;
    config.options.download.verify_sha256 = true;
    SyncEntry entry;
    entry.source = ObjectKey{"packs/sha.tar.gz"};
    entry.destination.path = "addons/sha";
    entry.destination.kind = DestinationKind::Directory;
    entry.extract = ExtractMode::After;
    entry.sha256 = std::string(64, 'a');
    config.files = {entry};

    const fs::path target = dir / "addons/sha";
    fs::create_directories(target);
    Check(WriteAll(target / "keep.txt", "keep"), "archive-sha: seed target");
    const fs::path staging = dir / "addons/sha.extract.tmp";
    const fs::path archive_temp = fs::path(staging.string() + ".part");
    const fs::path archive_meta = fs::path(archive_temp.string() + ".meta");

    ProgressTracker progress;
    CancellationToken token;
    const auto result =
        RunDownloader(backend, config, progress, token, false, nullptr);
    Check(!result.has_value(), "archive-sha: run fails");
    if (!result)
        CheckContains(result.error().message, "sha256 mismatch",
                      "archive-sha: mismatch reported");
    Check(ReadAll(target / "keep.txt") == "keep",
          "archive-sha: target untouched");
    Check(!fs::exists(target / "hello.txt"),
          "archive-sha: nothing published");
    Check(!fs::exists(staging), "archive-sha: staging cleaned");
    Check(!fs::exists(archive_temp), "archive-sha: temp archive removed");
    Check(!fs::exists(archive_meta), "archive-sha: meta removed");
}

void TestArchiveCancelMidStream()
{
    TempDir root("archive-cancel");
    const fs::path dir = root.path();
    const std::string payload = RandomBytes(64 * 1024);
    TempDir scratch("archive-cancel-src");
    const fs::path archive_path = scratch.path() / "cancel.tar.zst";
    Check(WriteTarArchive(archive_path, true, {{"dir/hello.txt", payload, false, ""}}),
          "archive-cancel: build tar.zst");
    FakeBackend inner;
    inner.objects["packs/cancel.tar.zst"] = ReadAll(archive_path);

    SyncConfig config = BaseConfig(dir);
    config.options.download.chunk_size = 1024;
    config.options.download.buffer_chunks = 1;
    config.options.download.verify_sha256 = false;
    SyncEntry entry;
    entry.source = ObjectKey{"packs/cancel.tar.zst"};
    entry.destination.path = "addons/cancel";
    entry.destination.kind = DestinationKind::Directory;
    entry.extract = ExtractMode::Stream;
    config.files = {entry};

    const fs::path target = dir / "addons/cancel";
    fs::create_directories(target);
    Check(WriteAll(target / "keep.txt", "keep"), "archive-cancel: seed target");
    const fs::path staging = dir / "addons/cancel.extract.tmp";

    ProgressTracker progress;
    CancellationToken token;
    CancelBackend backend(inner, token, 2);
    const auto result =
        RunDownloader(backend, config, progress, token, false, nullptr);
    Check(!result.has_value(), "archive-cancel: run fails");
    if (!result)
        CheckContains(result.error().message, "cancelled",
                      "archive-cancel: cancelled error");
    Check(ReadAll(target / "keep.txt") == "keep",
          "archive-cancel: target untouched");
    Check(!fs::exists(staging), "archive-cancel: staging cleaned");
    Check(!fs::exists(target / "dir/hello.txt"),
          "archive-cancel: no partial entry in target");
}

void TestArchiveUnsafeEntries()
{
    struct Case
    {
        std::string_view tag;
        TarEntrySpec spec;
    };
    const std::vector<Case> cases = {
        {"parent-escape", {"../escape.txt", "nope", false, ""}},
        {"absolute", {"/abs.txt", "nope", false, ""}},
        {"symlink", {"link", "", true, "hello.txt"}},
    };

    for (const Case &test : cases)
    {
        TempDir root(std::string("archive-unsafe-") +
                     std::string(test.tag));
        const fs::path dir = root.path();
        const fs::path archive_path =
            dir / (std::string(test.tag) + ".tar.zst");
        Check(WriteTarArchive(archive_path, true, {test.spec}),
              "unsafe: build archive");
        FakeBackend backend;
        backend.objects["packs/unsafe.tar.zst"] = ReadAll(archive_path);

        SyncConfig config = BaseConfig(dir);
        config.options.download.chunk_size = 1024;
        config.options.download.buffer_chunks = 1;
        config.options.download.verify_sha256 = false;
        SyncEntry entry;
        entry.source = ObjectKey{"packs/unsafe.tar.zst"};
        entry.destination.path = "addons/unsafe";
        entry.destination.kind = DestinationKind::Directory;
        entry.extract = ExtractMode::Stream;
        config.files = {entry};

        const fs::path target = dir / "addons/unsafe";
        fs::create_directories(target);
        Check(WriteAll(target / "keep.txt", "keep"), "unsafe: seed target");

        ProgressTracker progress;
        CancellationToken token;
        const auto result =
            RunDownloader(backend, config, progress, token, false, nullptr);
        Check(!result.has_value(),
              std::string("unsafe ") + std::string(test.tag) + ": run fails");
        Check(ReadAll(target / "keep.txt") == "keep",
              std::string("unsafe ") + std::string(test.tag) +
                  ": target untouched");
        Check(!fs::exists(target / test.spec.name),
              std::string("unsafe ") + std::string(test.tag) +
                  ": entry not published");
        Check(!fs::exists(dir / "addons" / test.spec.name),
              std::string("unsafe ") + std::string(test.tag) +
                  ": entry not beside target");
        Check(!fs::exists(dir / "addons/unsafe.extract.tmp"),
              std::string("unsafe ") + std::string(test.tag) +
                  ": staging cleaned");
        if (test.tag == "parent-escape")
            Check(!fs::exists(dir / "escape.txt"),
                  "unsafe parent-escape: nothing escaped the root");
    }
}

#endif // BUCKET_ARCHIVE_ENABLED

// ------------------------------------------------------------------ state

void TestMalformedStateIgnored()
{
    TempDir root("state-malformed");
    const fs::path dir = root.path();
    FakeBackend backend;
    backend.objects["packs/obj.bin"] = "AAAAAAAA";

    SyncConfig config = BaseConfig(dir);
    config.options.state_path = dir / "state.json";
    SyncEntry entry;
    entry.source = ObjectKey{"packs/obj.bin"};
    entry.destination.path = "addons/obj.bin";
    config.files = {entry};

    {
        ProgressTracker progress;
        CancellationToken token;
        const auto result =
            RunDownloader(backend, config, progress, token, false, nullptr);
        Check(result.has_value(), "state-malformed: first run succeeds");
        Check(ReadAll(dir / "addons/obj.bin") == "AAAAAAAA",
              "state-malformed: first content");
    }

    Check(WriteAll(config.options.state_path, "{ this is not valid json"),
          "state-malformed: corrupt manifest");

    // New content: only a re-download can pick it up after the manifest fails
    // to load. The target must not be deleted while the manifest is broken.
    backend.objects["packs/obj.bin"] = "BBBBBBBB";
    CountingBackend counting(backend);
    {
        ProgressTracker progress;
        CancellationToken token;
        const auto result =
            RunDownloader(counting, config, progress, token, false, nullptr);
        Check(result.has_value(), "state-malformed: second run succeeds");
        Check(fs::exists(dir / "addons/obj.bin"),
              "state-malformed: target not deleted");
        Check(ReadAll(dir / "addons/obj.bin") == "BBBBBBBB",
              "state-malformed: re-downloaded after malformed manifest");
        Check(!counting.Offsets().empty(),
              "state-malformed: range reads happened");
    }
}

void TestPruneRemoteDirectory()
{
    TempDir root("prune-remote");
    const fs::path dir = root.path();
    const std::string first_url = "https://cdn.example.test/p1.bin";
    const std::string second_url = "https://cdn.example.test/p2.bin";
    const std::string first = "AAAA";
    const std::string second = "BBBB";

    FakeHttpTransport http;
    ScriptedHttp server(http);
    ServedResource first_resource;
    first_resource.body = first;
    server.resources[first_url] = first_resource;
    ServedResource second_resource;
    second_resource.body = second;
    server.resources[second_url] = second_resource;

    FakeRemoteResolver resolver;
    resolver.transport = &http;
    resolver.handler = [&](const RemoteUrl &,
                           const CancellationToken &) -> Result<FetchPlan> {
        FetchPlan plan;
        plan.parts.push_back(MakePart(first_url, "p1.bin", first.size()));
        plan.parts.push_back(MakePart(second_url, "p2.bin", second.size()));
        return plan;
    };

    SyncConfig config = BaseConfig(dir);
    config.options.state_path = dir / "state.json";
    SyncEntry entry;
    entry.source = GamemapsUrl("https://www.gamemaps.com/details/88");
    entry.destination.path = "addons/shared";
    entry.destination.kind = DestinationKind::Directory;
    config.files = {entry};

    FakeBackend backend;
    {
        ProgressTracker progress;
        CancellationToken token;
        const auto result = RunDownloader(backend, config, progress, token,
                                          false, &resolver);
        Check(result.has_value(), "prune-remote: download succeeds");
    }
    Check(WriteAll(dir / "addons/shared/unrelated.txt", "keep me"),
          "prune-remote: seed unrelated file");

    const auto prune_report = PruneDownloadedFilesReport(config);
    const std::size_t removed = prune_report.removed;
    Check(removed == 2, "prune-remote: removed exactly two recorded files");
    Check(!fs::exists(dir / "addons/shared/p1.bin"),
          "prune-remote: p1 removed");
    Check(!fs::exists(dir / "addons/shared/p2.bin"),
          "prune-remote: p2 removed");
    Check(ReadAll(dir / "addons/shared/unrelated.txt") == "keep me",
          "prune-remote: unrelated file survives");
    Check(fs::exists(dir / "addons/shared"),
          "prune-remote: shared directory survives");
    Check(!Contains(prune_report.Summary(), "cannot"),
          "prune-remote: no removal error");

    StateStore state(config.options.state_path);
    Check(static_cast<bool>(state.Load()), "prune-remote: manifest readable");
    Check(state.Entries().empty(),
          "prune-remote: recorded entries erased after prune");
}

void TestCleanupExtractionEntries()
{
    TempDir root("clean-extraction");
    const fs::path dir = root.path();
    SyncConfig config = BaseConfig(dir);
    SyncEntry entry;
    entry.source = ObjectKey{"packs/archive.tar.gz"};
    entry.destination.path = "addons/extracted";
    entry.destination.kind = DestinationKind::Directory;
    entry.extract = ExtractMode::After;
    config.files = {entry};

    const fs::path target = dir / "addons/extracted";
    fs::create_directories(target);
    Check(WriteAll(target / "keep.txt", "keep"), "clean: seed target");

    const fs::path staging = dir / "addons/extracted.extract.tmp";
    fs::create_directories(staging / "leftover");
    Check(WriteAll(staging / "leftover/junk.txt", "junk"), "clean: seed staging");
    const fs::path archive_temp = fs::path(staging.string() + ".part");
    const fs::path archive_meta = fs::path(archive_temp.string() + ".meta");
    Check(WriteAll(archive_temp, "partial archive"), "clean: seed .part");
    Check(WriteAll(archive_meta, "label\n1\n"), "clean: seed .part.meta");

    const auto clean_report = CleanupPartialFilesReport(config);
    const std::size_t removed = clean_report.removed;
    Check(removed >= 3, "clean: removed staging, .part and .part.meta");
    Check(!fs::exists(staging), "clean: extraction staging removed");
    Check(!fs::exists(archive_temp), "clean: .part removed");
    Check(!fs::exists(archive_meta), "clean: .part.meta removed");
    Check(ReadAll(target / "keep.txt") == "keep",
          "clean: final target untouched");
    Check(!Contains(clean_report.Summary(), "cannot"),
          "clean: no removal error");
}

} // namespace

int main()
{
    TestHttpSizeHeadForbidden();
    TestHttpSizeProbeWithoutContentRange();
    TestHttpRangeFailures();
    TestResolverRetry500();
    TestResolver404Permanent();
    TestResolverMalformedJson();
    TestResolverMalformedShapes();
    TestResolverEmptyFileUrl();
    TestRemoteShaMismatch();
    TestRemoteChunkErrorClassification();
    TestRemoteCollectionPartialFailure();
    TestSteamDuplicateFilenames();
    TestSteamSanitizedFilenameCollision();
    TestDuplicateTargetEntries();
    TestCancellation();

#ifdef BUCKET_ARCHIVE_ENABLED
    TestArchiveTruncatedStream();
    TestArchiveCorruptAfter();
    TestArchiveGarbageRawFallback();
    TestArchiveExistingTargetMerge();
    TestArchiveResumeIdentity();
    TestArchiveShaMismatchRemovesTemp();
    TestArchiveCancelMidStream();
    TestArchiveUnsafeEntries();
#endif

    TestMalformedStateIgnored();
    TestPruneRemoteDirectory();
    TestCleanupExtractionEntries();

    if (g_failures != 0)
    {
        std::cerr << g_failures << " fault-injection check(s) failed\n";
        return 1;
    }
    std::cout << "fault injection tests passed\n";
    return 0;
}
