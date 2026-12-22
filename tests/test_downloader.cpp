#include "bucket_sync/downloader.h"
#include "retry.h"
#include "bucket_sync/sha256.h"

#include "fake_http.h"
#include "fake_resolver.h"
#include "maintenance_test_helpers.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <map>
#include <string>
#include <string_view>
#include <thread>
#include <utility>

namespace
{

class RecordingClock final : public bucket_sync::Clock
{
public:
    mutable TimePoint now{};
    mutable std::vector<std::chrono::milliseconds> sleeps;

    [[nodiscard]] TimePoint Now() const noexcept override { return now; }
    void SleepFor(std::chrono::milliseconds duration) const noexcept override
    {
        sleeps.push_back(duration);
        now += duration;
    }
};

bucket_sync::OwnershipRepository TestOwnership(const bucket_sync::SyncConfig &config)
{
    return bucket_sync::OwnershipRepository(config.options.state_path);
}

class FakeBackend final : public bucket_sync::StorageBackend
{
public:
    std::map<std::string, std::string> objects;

    bucket_sync::Result<bucket_sync::ObjectInfo>
    Stat(std::string_view key) override
    {
        auto it = objects.find(std::string(key));
        if (it == objects.end())
            return bucket_sync::Fail("not found");
        bucket_sync::ObjectInfo info;
        info.size = it->second.size();
        return info;
    }

    bucket_sync::Result<void> ReadRange(std::string_view key,
                                        std::uint64_t offset,
                                        std::span<std::byte> out) override
    {
        auto it = objects.find(std::string(key));
        if (it == objects.end() || offset + out.size() > it->second.size())
            return bucket_sync::Fail("range not found");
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

// Fails ReadRange `failures` times with a retryable error, then succeeds.
class FlakyBackend final : public bucket_sync::StorageBackend
{
public:
    std::string content;
    // ReadRange is called concurrently by download workers; keep the injected
    // failure counters thread-safe so TSan does not flag the test double.
    std::atomic<int> failures{0};
    std::atomic<int> stat_failures{0};
    bool fatal = false;

    bucket_sync::Result<bucket_sync::ObjectInfo>
    Stat(std::string_view) override
    {
        if (stat_failures.load(std::memory_order_relaxed) > 0)
        {
            stat_failures.fetch_sub(1, std::memory_order_relaxed);
            return bucket_sync::Fail("timeout");
        }
        bucket_sync::ObjectInfo info;
        info.size = content.size();
        return info;
    }

    bucket_sync::Result<void> ReadRange(std::string_view, std::uint64_t offset,
                                        std::span<std::byte> out) override
    {
        if (fatal)
            return bucket_sync::Fail("not found");
        if (failures.load(std::memory_order_relaxed) > 0)
        {
            failures.fetch_sub(1, std::memory_order_relaxed);
            return bucket_sync::Fail("timeout");
        }
        if (offset + out.size() > content.size())
            return bucket_sync::Fail("short read");
        const auto source =
            std::span(content).subspan(static_cast<std::size_t>(offset),
                                       out.size());
        std::transform(source.begin(), source.end(), out.begin(),
                       [](char c) {
                           return static_cast<std::byte>(
                               static_cast<unsigned char>(c));
                       });
        return {};
    }
};

std::string ReadAll(const std::filesystem::path &path)
{
    std::ifstream in(path, std::ios::binary);
    return std::string(std::istreambuf_iterator<char>(in), {});
}

int Fail(const char *what)
{
    std::cerr << "FAIL: " << what << '\n';
    return 1;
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

// Serves in-memory bodies over the FakeHttpTransport: HEAD reports the size,
// GET honours the Range header the way HttpByteSource expects.
class FakeRemoteServer
{
public:
    FakeRemoteServer(FakeHttpTransport &http,
                     std::map<std::string, std::string> bodies)
        : http_(http), bodies_(std::move(bodies))
    {
        http_.handler = [this](const bucket_sync::HttpRequest &request)
            -> bucket_sync::Result<bucket_sync::HttpResponse> {
            return Handle(request);
        };
    }

    FakeRemoteServer(const FakeRemoteServer &) = delete;
    FakeRemoteServer &operator=(const FakeRemoteServer &) = delete;

    [[nodiscard]] std::size_t Count(const std::string &method) const
    {
        std::size_t count = 0;
        for (const bucket_sync::HttpRequest &request : http_.requests)
        {
            if (request.method == method)
                ++count;
        }
        return count;
    }

private:
    [[nodiscard]] bucket_sync::Result<bucket_sync::HttpResponse>
    Handle(const bucket_sync::HttpRequest &request)
    {
        using namespace bucket_sync;
        // The file-local `Fail` above returns int; this handler needs the
        // Result-returning bucket_sync::Fail.
        using bucket_sync::Fail;
        const auto it = bodies_.find(request.url);
        if (it == bodies_.end())
            return Fail("unexpected url " + request.url);
        const std::string &content = it->second;

        if (request.method == "HEAD")
        {
            return MakeHttpResponse(
                200, "",
                {HttpHeader{"Content-Length", std::to_string(content.size())}});
        }
        if (request.method != "GET")
            return Fail("unexpected method " + request.method);

        std::string range;
        for (const HttpHeader &header : request.headers)
        {
            if (header.name == "Range")
                range = header.value;
        }
        if (range.rfind("bytes=", 0) != 0)
            return Fail("missing Range header for " + request.url);
        const std::string spec = range.substr(6);
        const std::size_t dash = spec.find('-');
        if (dash == std::string::npos)
            return Fail("malformed Range header for " + request.url);
        bool first_ok = false;
        bool last_ok = false;
        const std::uint64_t first = ParseU64(spec.substr(0, dash), first_ok);
        const std::uint64_t last = ParseU64(spec.substr(dash + 1), last_ok);
        if (!first_ok || !last_ok || first > last || last >= content.size())
            return Fail("range out of bounds for " + request.url);
        const std::size_t length = static_cast<std::size_t>(last - first + 1);
        return MakeHttpResponse(
            206, content.substr(static_cast<std::size_t>(first), length),
            {HttpHeader{"Content-Range", "bytes " + std::to_string(first) + "-" +
                                            std::to_string(last) + "/" +
                                            std::to_string(content.size())}});
    }

    FakeHttpTransport &http_;
    std::map<std::string, std::string> bodies_;
};

bucket_sync::SyncConfig MakeRemoteConfig(const std::filesystem::path &root)
{
    bucket_sync::SyncConfig config;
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

bucket_sync::FetchPart MakePart(std::string url, std::string filename,
                                std::uint64_t size)
{
    bucket_sync::FetchPart part;
    part.url = std::move(url);
    part.filename = std::move(filename);
    part.size = size;
    part.size_known = true;
    return part;
}

// Single URL entry with a file destination, then a second run that must skip
// all range reads because the state manifest matches.
int TestRemoteSingleFile()
{
    namespace fs = std::filesystem;
    using namespace bucket_sync;

    const auto root = fs::temp_directory_path() /
                      ("bucket_sync_remote_file_" + std::to_string(std::rand()));
    fs::create_directories(root);
    SyncConfig config = MakeRemoteConfig(root);
    config.options.state_path = root / "state.json";

    const std::string content = "0123456789abcdefghij"; // 20 bytes, 5 chunks
    const std::string page1 = "https://www.gamemaps.com/details/1";
    const std::string page2 = "https://www.gamemaps.com/details/2";
    const std::string file_url = "https://cdn.example.test/file.bin";

    FakeHttpTransport http;
    FakeRemoteServer server(http, {{file_url, content}});
    FakeRemoteResolver resolver;
    resolver.transport = &http;
    resolver.handler = [&](const RemoteUrl &,
                           const CancellationToken &) -> Result<FetchPlan> {
        FetchPlan plan;
        plan.name = "item";
        FetchPart part = MakePart(file_url, "file.bin", content.size());
        // Force the HEAD size probe so HttpByteSource::Size() is covered.
        part.size_known = false;
        plan.parts.push_back(part);
        return plan;
    };

    SyncEntry entry;
    entry.source = RemoteUrl{page1, RemoteKind::Gamemaps};
    entry.destination.path = "addons/file.bin";
    entry.destination.kind = DestinationKind::File;
    config.files = {entry};

    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    ChunkedDownloader downloader(backend, config, progress, token, {}, false,
                                 &resolver, TestOwnership(config));
    const auto result = downloader.Run();
    if (!result)
        return Fail(("remote single: " + result.error().Format()).c_str());
    if (ReadAll(root / "addons/file.bin") != content)
        return Fail("remote single content");
    if (fs::exists(root / "addons/file.bin.part"))
        return Fail("remote single part left");
    const auto snapshot = progress.Snapshot();
    if (snapshot.state != SyncState::Completed)
        return Fail("remote single completed state");
    if (snapshot.bytes_done != content.size() || snapshot.files_done != 1)
        return Fail("remote single progress counters");
    if (resolver.requests.size() != 1)
        return Fail("remote single resolve count");
    if (server.Count("GET") != 5)
        return Fail("remote single range request count");

    // Second run: the page URL changes and is re-resolved (so Workshop changes
    // are visible), but the resolved file URL is unchanged, so the manifest
    // matches and no range is read.
    config.files[0].source = RemoteUrl{page2, RemoteKind::Gamemaps};
    http.requests.clear();
    ProgressTracker skip_progress;
    ChunkedDownloader skip_downloader(backend, config, skip_progress, token, {},
                                      false, &resolver,
                                      TestOwnership(config));
    const auto skip_result = skip_downloader.Run();
    if (!skip_result)
        return Fail(("remote skip: " + skip_result.error().Format()).c_str());
    if (server.Count("GET") != 0)
        return Fail("remote skip read ranges");
    if (server.Count("HEAD") != 1)
        return Fail("remote skip size probe");
    if (resolver.requests.size() != 2)
        return Fail("remote skip re-resolve count");
    if (skip_progress.Snapshot().state != SyncState::Completed)
        return Fail("remote skip completed state");
    if (ReadAll(root / "addons/file.bin") != content)
        return Fail("remote skip content");

    // No automatic fallback: a resolve failure aborts even when a cached
    // target exists (transactional isolation). The warning path is logged and
    // the cached bytes are left untouched.
    resolver.handler = [](const RemoteUrl &, const CancellationToken &)
        -> Result<FetchPlan> {
        return bucket_sync::Fail("http 404 not found");
    };
    const std::size_t get_before = server.Count("GET");
    ProgressTracker cached_progress;
    ChunkedDownloader cached_downloader(backend, config, cached_progress, token,
                                        {}, false, &resolver,
                                        TestOwnership(config));
    const auto cached_result = cached_downloader.Run();
    if (cached_result)
        return Fail("resolve failure used an automatic fallback");
    if (ReadAll(root / "addons/file.bin") != content)
        return Fail("resolve failure modified the cached target");
    if (server.Count("GET") != get_before)
        return Fail("resolve failure read ranges");

    std::error_code ec;
    fs::remove_all(root, ec);
    return 0;
}

// Collection page resolving to two parts with a directory destination.
int TestRemoteCollection()
{
    namespace fs = std::filesystem;
    using namespace bucket_sync;

    const auto root = fs::temp_directory_path() /
                      ("bucket_sync_remote_coll_" + std::to_string(std::rand()));
    fs::create_directories(root);
    SyncConfig config = MakeRemoteConfig(root);
    config.options.state_path = root / "state.json";

    const std::string page = "https://www.gamemaps.com/details/42";
    const std::string first_url = "https://cdn.example.test/c1m1.bin";
    const std::string second_url = "https://cdn.example.test/c2m2.bin";
    const std::string first = "AAAA";
    const std::string second = "BBBB";

    FakeHttpTransport http;
    FakeRemoteServer server(
        http, {{first_url, first}, {second_url, second}});
    FakeRemoteResolver resolver;
    resolver.transport = &http;
    resolver.handler = [&](const RemoteUrl &,
                           const CancellationToken &) -> Result<FetchPlan> {
        FetchPlan plan;
        plan.name = "collection";
        // Hostile names must be collapsed to one safe component.
        plan.parts.push_back(
            MakePart(first_url, "../../evil/c1m1.bin", first.size()));
        plan.parts.push_back(
            MakePart(second_url, "c2m2.bin?download=1", second.size()));
        return plan;
    };

    SyncEntry entry;
    entry.source = RemoteUrl{page, RemoteKind::Gamemaps};
    entry.destination.path = "addons/collection";
    entry.destination.kind = DestinationKind::Directory;
    config.files = {entry};

    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    ChunkedDownloader downloader(backend, config, progress, token, {}, false,
                                 &resolver, TestOwnership(config));
    const auto result = downloader.Run();
    if (!result)
        return Fail(("remote collection: " + result.error().Format()).c_str());
    if (ReadAll(root / "addons/collection/c1m1.bin") != first)
        return Fail("remote collection first part");
    if (ReadAll(root / "addons/collection/c2m2.bin") != second)
        return Fail("remote collection second part");
    if (fs::exists(root / "addons/collection/evil"))
        return Fail("remote collection kept traversal component");
    const auto snapshot = progress.Snapshot();
    if (snapshot.state != SyncState::Completed)
        return Fail("remote collection completed state");
    if (snapshot.files_total != 2 || snapshot.files_done != 2)
        return Fail("remote collection file counters");
    if (snapshot.bytes_done != first.size() + second.size())
        return Fail("remote collection byte counters");
    if (resolver.requests.size() != 1)
        return Fail("remote collection resolve count");

    // Two parts that sanitize to the same target are deduped within the plan.
    const auto duplicate_root = fs::temp_directory_path() /
                                ("bucket_sync_remote_dup_" +
                                 std::to_string(std::rand()));
    fs::create_directories(duplicate_root);
    SyncConfig duplicate_config = MakeRemoteConfig(duplicate_root);
    FakeRemoteResolver duplicate_resolver;
    duplicate_resolver.transport = &http;
    duplicate_resolver.handler = [&](const RemoteUrl &,
                                     const CancellationToken &)
        -> Result<FetchPlan> {
        FetchPlan plan;
        plan.parts.push_back(MakePart(first_url, "same.bin", first.size()));
        plan.parts.push_back(MakePart(second_url, "./same.bin", second.size()));
        return plan;
    };
    SyncEntry duplicate_entry = entry;
    duplicate_config.files = {duplicate_entry};
    ProgressTracker duplicate_progress;
    ChunkedDownloader duplicate_downloader(
        backend, duplicate_config, duplicate_progress, token, {}, false,
        &duplicate_resolver, TestOwnership(duplicate_config));
    const auto duplicate_result = duplicate_downloader.Run();
    if (!duplicate_result)
        return Fail(("duplicate remote target rejected: " +
                     duplicate_result.error().Format())
                        .c_str());
    const auto deduped_root =
        duplicate_config.options.root / "addons/collection";
    if (!fs::exists(deduped_root / "same.bin") ||
        !fs::exists(deduped_root / "same-2.bin"))
        return Fail("duplicate remote target was not deduped");

    std::error_code ec;
    fs::remove_all(root, ec);
    fs::remove_all(duplicate_root, ec);
    return 0;
}

// A file destination cannot absorb a multi-part plan.
int TestRemoteFileDestMultipleParts()
{
    namespace fs = std::filesystem;
    using namespace bucket_sync;

    const auto root = fs::temp_directory_path() /
                      ("bucket_sync_remote_multi_" +
                       std::to_string(std::rand()));
    fs::create_directories(root);
    SyncConfig config = MakeRemoteConfig(root);

    FakeHttpTransport http;
    FakeRemoteServer server(
        http, {{"https://cdn.example.test/a.vpk", "AAAA"},
               {"https://cdn.example.test/b.vpk", "BBBB"}});
    FakeRemoteResolver resolver;
    resolver.transport = &http;
    resolver.handler = [&](const RemoteUrl &,
                           const CancellationToken &) -> Result<FetchPlan> {
        FetchPlan plan;
        plan.parts.push_back(
            MakePart("https://cdn.example.test/a.vpk", "a.vpk", 4));
        plan.parts.push_back(
            MakePart("https://cdn.example.test/b.vpk", "b.vpk", 4));
        return plan;
    };

    SyncEntry entry;
    entry.source = RemoteUrl{"https://www.gamemaps.com/details/7",
                             RemoteKind::Gamemaps};
    entry.destination.path = "addons/one.vpk";
    entry.destination.kind = DestinationKind::File;
    config.files = {entry};

    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    ChunkedDownloader downloader(backend, config, progress, token, {}, false,
                                 &resolver, TestOwnership(config));
    const auto result = downloader.Run();
    if (result)
        return Fail("multi-part file destination accepted");
    const std::string message = result.error().message;
    if (message.find("expands to 2 files") == std::string::npos ||
        message.find("dest must end with '/'") == std::string::npos)
        return Fail(("multi-part error unclear: " + message).c_str());
    if (fs::exists(root / "addons/one.vpk") ||
        fs::exists(root / "addons/one.vpk.part"))
        return Fail("multi-part wrote files");
    if (progress.Snapshot().state != SyncState::Idle)
        return Fail("multi-part progress started");

    std::error_code ec;
    fs::remove_all(root, ec);
    return 0;
}

// Forced runs retry a transient resolver failure until it succeeds.
int TestRemoteResolverRetry()
{
    namespace fs = std::filesystem;
    using namespace bucket_sync;

    const auto root = fs::temp_directory_path() /
                      ("bucket_sync_remote_retry_" +
                       std::to_string(std::rand()));
    fs::create_directories(root);
    SyncConfig config = MakeRemoteConfig(root);
    config.options.download.retries = 0;

    const std::string url = "https://cdn.example.test/retry.bin";
    const std::string content = "abcdefgh";
    FakeHttpTransport http;
    FakeRemoteServer server(http, {{url, content}});
    FakeRemoteResolver resolver;
    resolver.transport = &http;
    bool failed_once = false;
    resolver.handler = [&](const RemoteUrl &remote,
                           const CancellationToken &) -> Result<FetchPlan> {
        if (!failed_once)
        {
            failed_once = true;
            return bucket_sync::Fail("timeout");
        }
        FetchPlan plan;
        plan.parts.push_back(
            MakePart(remote.value, "retry.bin", content.size()));
        return plan;
    };

    SyncEntry entry;
    entry.source = RemoteUrl{url, RemoteKind::Gamemaps};
    entry.destination.path = "addons/retry.bin";
    config.files = {entry};

    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    ChunkedDownloader downloader(backend, config, progress, token, {}, true,
                                 &resolver, TestOwnership(config));
    const auto result = downloader.Run();
    if (!result)
        return Fail(("remote retry: " + result.error().Format()).c_str());
    if (ReadAll(root / "addons/retry.bin") != content)
        return Fail("remote retry content");
    if (resolver.requests.size() < 2)
        return Fail("remote retry resolve count");

    std::error_code ec;
    fs::remove_all(root, ec);
    return 0;
}

// A permanent resolver error aborts even a forced run after one attempt.
int TestRemoteResolverUnrecoverable()
{
    namespace fs = std::filesystem;
    using namespace bucket_sync;

    const auto root = fs::temp_directory_path() /
                      ("bucket_sync_remote_404_" + std::to_string(std::rand()));
    fs::create_directories(root);
    SyncConfig config = MakeRemoteConfig(root);

    FakeHttpTransport http;
    FakeRemoteServer server(http, {});
    FakeRemoteResolver resolver;
    resolver.transport = &http;
    resolver.handler = [&](const RemoteUrl &,
                           const CancellationToken &) -> Result<FetchPlan> {
        return bucket_sync::Fail("http 404 for https://www.gamemaps.com/details/404");
    };

    SyncEntry entry;
    entry.source = RemoteUrl{"https://www.gamemaps.com/details/404",
                             RemoteKind::Gamemaps};
    entry.destination.path = "addons/missing.vpk";
    config.files = {entry};

    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    ChunkedDownloader downloader(backend, config, progress, token, {}, true,
                                 &resolver, TestOwnership(config));
    const auto result = downloader.Run();
    if (result)
        return Fail("unrecoverable resolve accepted");
    if (resolver.requests.size() != 1)
        return Fail("unrecoverable resolve retried");
    if (result.error().message.find("404") == std::string::npos)
        return Fail(("unrecoverable error unclear: " +
                     result.error().Format())
                        .c_str());

    std::error_code ec;
    fs::remove_all(root, ec);
    return 0;
}

// Cancellation before planning must not call the resolver.
int TestRemoteCancelled()
{
    namespace fs = std::filesystem;
    using namespace bucket_sync;

    const auto root = fs::temp_directory_path() /
                      ("bucket_sync_remote_cancel_" +
                       std::to_string(std::rand()));
    fs::create_directories(root);
    SyncConfig config = MakeRemoteConfig(root);

    FakeHttpTransport http;
    FakeRemoteServer server(http,
                            {{"https://cdn.example.test/cancel.bin", "AAAA"}});
    FakeRemoteResolver resolver;
    resolver.transport = &http;
    resolver.handler = [&](const RemoteUrl &,
                           const CancellationToken &) -> Result<FetchPlan> {
        return bucket_sync::Fail("resolver must not run after cancel");
    };

    SyncEntry entry;
    entry.source = RemoteUrl{"https://cdn.example.test/cancel.bin",
                             RemoteKind::Gamemaps};
    entry.destination.path = "addons/cancel.bin";
    config.files = {entry};

    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    token.RequestCancel();
    ChunkedDownloader downloader(backend, config, progress, token, {}, false,
                                 &resolver, TestOwnership(config));
    const auto result = downloader.Run();
    if (result)
        return Fail("cancel accepted");
    if (result.error().message != "cancelled")
        return Fail(("cancel error: " + result.error().Format()).c_str());
    if (!resolver.requests.empty())
        return Fail("cancel resolved anyway");
    if (fs::exists(root / "addons/cancel.bin"))
        return Fail("cancel wrote target");

    std::error_code ec;
    fs::remove_all(root, ec);
    return 0;
}

// Remote collection clean/prune: only recorded parts are removed, the shared
// directory and unrelated files survive.
int TestRemoteCollectionPrune()
{
    namespace fs = std::filesystem;
    using namespace bucket_sync;

    const auto root = fs::temp_directory_path() /
                      ("bucket_sync_remote_prune_" +
                       std::to_string(std::rand()));
    fs::create_directories(root);
    SyncConfig config = MakeRemoteConfig(root);
    config.options.state_path = root / "state.json";

    const std::string first_url = "https://cdn.example.test/p1.bin";
    const std::string second_url = "https://cdn.example.test/p2.bin";
    const std::string first = "AAAA";
    const std::string second = "BBBB";

    FakeHttpTransport http;
    FakeRemoteServer server(
        http, {{first_url, first}, {second_url, second}});
    FakeRemoteResolver resolver;
    resolver.transport = &http;
    resolver.handler = [&](const RemoteUrl &,
                           const CancellationToken &) -> Result<FetchPlan> {
        FetchPlan plan;
        auto first_part = MakePart(first_url, "p1.bin", first.size());
        first_part.identity = "steam:101";
        plan.parts.push_back(std::move(first_part));
        auto second_part = MakePart(second_url, "p2.bin", second.size());
        second_part.identity = "steam:102";
        plan.parts.push_back(std::move(second_part));
        return plan;
    };

    SyncEntry entry;
    entry.source = RemoteUrl{"https://www.gamemaps.com/details/99",
                             RemoteKind::Gamemaps};
    entry.destination.path = "addons/shared";
    entry.destination.kind = DestinationKind::Directory;
    config.files = {entry};

    FakeBackend backend;
    ProgressTracker progress;
    CancellationToken token;
    ChunkedDownloader downloader(backend, config, progress, token, {}, false,
                                 &resolver, TestOwnership(config));
    const auto result = downloader.Run();
    if (!result)
        return Fail(("remote collection prune run: " +
                     result.error().Format())
                        .c_str());
    if (ReadAll(root / "addons/shared/p1.bin") != first)
        return Fail("remote prune run content");

    // A shared directory: this file is not ours and must survive prune.
    {
        std::ofstream unrelated(root / "addons/shared/unrelated.txt",
                                std::ios::binary);
        unrelated << "keep me";
    }
    // Partial leftovers of a recorded part, plus a stale extraction staging.
    {
        std::ofstream part(root / "addons/shared/p1.bin.part", std::ios::binary);
        part << "partial";
        std::ofstream digest(root / "addons/shared/p1.bin.part.sha256",
                             std::ios::binary);
        digest << "digest";
        fs::create_directories(root / "addons/shared.extract.tmp");
        std::ofstream staging(root / "addons/shared.extract.tmp/junk.txt",
                              std::ios::binary);
        staging << "junk";
    }

    const auto clean_report = CleanupPartialFilesReport(config);
    if (clean_report.Summary().find("cannot") != std::string::npos)
    {
        std::cerr << "clean error: " << clean_report.Summary() << '\n';
        return Fail("clean reported an error");
    }
    if (fs::exists(root / "addons/shared/p1.bin.part") ||
        fs::exists(root / "addons/shared/p1.bin.part.sha256"))
        return Fail("clean left remote part sidecars");
    if (fs::exists(root / "addons/shared.extract.tmp"))
        return Fail("clean left extraction staging");
    if (!fs::exists(root / "addons/shared/p1.bin"))
        return Fail("clean removed a finished remote part");

    const std::size_t removed = PruneDownloadedFilesReport(config).removed;
    if (removed != 2)
        return Fail("remote prune removed count");
    if (fs::exists(root / "addons/shared/p1.bin") ||
        fs::exists(root / "addons/shared/p2.bin"))
        return Fail("remote prune kept recorded files");
    if (!fs::exists(root / "addons/shared/unrelated.txt") ||
        ReadAll(root / "addons/shared/unrelated.txt") != "keep me")
        return Fail("remote prune removed an unrelated file");
    if (!fs::exists(root / "addons/shared"))
        return Fail("remote prune removed the shared directory");

    StateStore state(config.options.state_path);
    if (!state.Load())
    {
        return Fail("state manifest unreadable after prune");
    }
    if (!state.Entries().empty())
        return Fail("remote prune did not erase state entries");

    std::error_code ec;
    fs::remove_all(root, ec);
    return 0;
}

int RunRemoteTests()
{
    if (const int rc = TestRemoteSingleFile(); rc != 0)
        return rc;
    if (const int rc = TestRemoteCollection(); rc != 0)
        return rc;
    if (const int rc = TestRemoteFileDestMultipleParts(); rc != 0)
        return rc;
    if (const int rc = TestRemoteResolverRetry(); rc != 0)
        return rc;
    if (const int rc = TestRemoteResolverUnrecoverable(); rc != 0)
        return rc;
    if (const int rc = TestRemoteCancelled(); rc != 0)
        return rc;
    if (const int rc = TestRemoteCollectionPrune(); rc != 0)
        return rc;
    return 0;
}

} // namespace

int main()
{
    using bucket_sync::Error;
    using bucket_sync::ErrorKind;
    using bucket_sync::IsUnrecoverableError;
    if (!IsUnrecoverableError(Error{"opaque", 0, 0, ErrorKind::NotFound}) ||
        !IsUnrecoverableError(Error{"opaque", 0, 0, ErrorKind::Permission}) ||
        !IsUnrecoverableError(
            Error{"opaque", 0, 0, ErrorKind::InvalidArgument}) ||
        IsUnrecoverableError(Error{"not found", 0, 0, ErrorKind::Io}) ||
        IsUnrecoverableError(
            Error{"rate limited", 0, 0, ErrorKind::RateLimited}) ||
        !IsUnrecoverableError(Error{"http 404", 0, 0, ErrorKind::Other}) ||
        IsUnrecoverableError(Error{"timeout", 0, 0, ErrorKind::Timeout}) ||
        !IsUnrecoverableError(Error{"cancelled", 0, 0, ErrorKind::Cancelled}))
        return Fail("structured retry classification");

    RecordingClock recording_clock;
    bucket_sync::CancellationToken sleep_token;
    bucket_sync::SleepUnlessCancelled(sleep_token, 120, recording_clock);
    if (recording_clock.now !=
            std::chrono::steady_clock::time_point(
                std::chrono::milliseconds(120)) ||
        recording_clock.sleeps.size() != 3 ||
        recording_clock.sleeps[0] != std::chrono::milliseconds(50) ||
        recording_clock.sleeps[1] != std::chrono::milliseconds(50) ||
        recording_clock.sleeps[2] != std::chrono::milliseconds(20))
        return Fail("injected clock cancellation-aware sleep");

    if (bucket_sync::Sha256::Hex(bucket_sync::Sha256::Hash(
            std::as_bytes(std::span(std::string_view("abc"))))) !=
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
        return Fail("sha256 abc vector");

    const auto root = std::filesystem::temp_directory_path() /
                      ("bucket_sync_dl_" + std::to_string(std::rand()));
    std::filesystem::create_directories(root);
    const std::string content = "0123456789abcdefghij"; // 20 bytes, 5 chunks of 4

    bucket_sync::SyncConfig config;
    config.storage.bucket = "b";
    config.options.root = root;
    config.options.download.chunk_size = 4;
    config.options.download.threads = 2;
    config.options.download.buffer_chunks = 4;
    config.options.download.verify_sha256 = true;

    bucket_sync::SyncEntry entry;
    entry.source = bucket_sync::ObjectKey{"a.bin"};
    entry.destination.path = "addons/a.bin";
    entry.sha256 = bucket_sync::Sha256::Hex(bucket_sync::Sha256::Hash(
        std::as_bytes(std::span(content))));
    bucket_sync::SyncEntry disabled;
    disabled.source = bucket_sync::ObjectKey{"missing.bin"};
    disabled.destination.path = "addons/disabled.bin";
    disabled.sync = false;
    config.files = {entry, disabled};

    FakeBackend backend;
    backend.objects["a.bin"] = content;

    bucket_sync::ProgressTracker progress;
    bucket_sync::CancellationToken token;
    bucket_sync::ChunkedDownloader downloader(
        backend, config, progress, token, {}, false, nullptr,
        TestOwnership(config));

    const auto initial_result = downloader.Run();
    if (!initial_result)
        return Fail(("download: " + initial_result.error().Format()).c_str());
    if (ReadAll(root / "addons/a.bin") != content)
        return Fail("downloaded content");
    if (std::filesystem::exists(root / "addons/a.bin.part"))
        return Fail("part file left");
    if (progress.Snapshot().state != bucket_sync::SyncState::Completed)
        return Fail("completed state");

    {
        std::ofstream part(root / "addons/a.bin.part", std::ios::binary);
        part << "partial";
        std::ofstream bitmap(root / "addons/a.bin.part.bitmap", std::ios::binary);
        bitmap << "\1";
        std::ofstream digest(root / "addons/a.bin.part.sha256", std::ios::binary);
        digest << "digest";
        std::ofstream durable(root / "addons/a.bin.part.durable", std::ios::binary);
        durable << "marker";
        std::ofstream disabled_part(root / "addons/disabled.bin.part",
                                    std::ios::binary);
        disabled_part << "disabled";
        const std::size_t removed =
            bucket_sync::CleanupPartialFilesReport(config).removed;
        if (removed != 5)
            return Fail("cleanup removed count");
        if (std::filesystem::exists(root / "addons/a.bin.part"))
            return Fail("cleanup left part");
        if (std::filesystem::exists(root / "addons/a.bin.part.sha256"))
            return Fail("cleanup left digest");
        if (std::filesystem::exists(root / "addons/disabled.bin.part"))
            return Fail("cleanup skipped disabled entry");
        if (ReadAll(root / "addons/a.bin") != content)
            return Fail("cleanup touched target");
    }

    // Same-name update semantics: new remote content replaces the old file.
    const std::string updated = "ABCDEFGHIJ";
    backend.objects["a.bin"] = updated;
    config.files[0].sha256 = bucket_sync::Sha256::Hex(bucket_sync::Sha256::Hash(
        std::as_bytes(std::span(updated))));
    const auto update_result = downloader.Run();
    if (!update_result)
        return Fail(("update: " + update_result.error().Format()).c_str());
    if (ReadAll(root / "addons/a.bin") != updated)
        return Fail("updated content");

    // Hash mismatch keeps the old target and leaves the part for diagnosis.
    backend.objects["a.bin"] = "mismatch";
    config.files[0].sha256 = std::string(64, '0');
    if (downloader.Run())
        return Fail("hash mismatch accepted");
    if (ReadAll(root / "addons/a.bin") != updated)
        return Fail("old file not preserved");

    // Cancellation: target must remain untouched.
    backend.objects["a.bin"] = content;
    bucket_sync::CancellationToken cancel_token;
    cancel_token.RequestCancel();
    bucket_sync::ChunkedDownloader cancelled(
        backend, config, progress, cancel_token, {}, false, nullptr,
        TestOwnership(config));
    if (cancelled.Run())
        return Fail("cancel accepted");

    {
        // Crash-consistency resume: bitmap + chunk digests must be trusted
        // only after the chunk bytes are re-hashed.
        const auto resume_root = std::filesystem::temp_directory_path() /
                                 ("bucket_sync_resume_" + std::to_string(std::rand()));
        std::filesystem::create_directories(resume_root / "addons");
        const auto part = resume_root / "addons/a.bin.part";
        {
            std::ofstream out(part, std::ios::binary | std::ios::trunc);
            out.write(content.data(), 8);
        }
        {
            std::ofstream out(resume_root / "addons/a.bin.part.bitmap",
                              std::ios::binary | std::ios::trunc);
            // Deliberately lose the second bitmap bit: the digest for chunk 1
            // survived, so recovery must rebuild it instead of re-downloading.
            const std::array<unsigned char, 5> bits{1, 0, 0, 0, 0};
            out.write(reinterpret_cast<const char *>(bits.data()), bits.size());
        }
        {
            std::ofstream out(resume_root / "addons/a.bin.part.sha256",
                              std::ios::binary | std::ios::trunc);
            out.write("BSH1", 4);
            const auto write64 = [&out](std::uint64_t v) {
                for (int i = 0; i < 8; ++i)
                {
                    const auto b = static_cast<unsigned char>(v & 0xff);
                    out.write(reinterpret_cast<const char *>(&b), 1);
                    v >>= 8;
                }
            };
            write64(4);
            write64(5);
            for (int chunk = 0; chunk < 5; ++chunk)
            {
                std::array<std::byte, 32> digest{};
                if (chunk < 2)
                {
                    digest = bucket_sync::Sha256::Hash(
                        std::as_bytes(std::span(content)).subspan(
                            static_cast<std::size_t>(chunk) * 4, 4));
                }
                out.write(reinterpret_cast<const char *>(digest.data()), digest.size());
            }
        }

        bucket_sync::SyncConfig resume_config = config;
        resume_config.options.root = resume_root;
        resume_config.files[0].sha256 = entry.sha256;
        bucket_sync::ProgressTracker resume_progress;
        bucket_sync::CancellationToken resume_token;
        bucket_sync::ChunkedDownloader resume_downloader(
            backend, resume_config, resume_progress, resume_token, {}, false,
            nullptr, TestOwnership(resume_config));
        const auto resume_result = resume_downloader.Run();
        if (!resume_result)
        {
            std::cerr << "resume error: " << resume_result.error().Format()
                      << "\n";
            return Fail("resume download failed");
        }
        if (ReadAll(resume_root / "addons/a.bin") != content)
            return Fail("resume content mismatch");
        if (std::filesystem::exists(part) ||
            std::filesystem::exists(resume_root / "addons/a.bin.part.bitmap") ||
            std::filesystem::exists(resume_root / "addons/a.bin.part.sha256"))
            return Fail("resume sidecars left behind");
        std::error_code remove_ec;
        std::filesystem::remove_all(resume_root, remove_ec);
    }

    {
        const std::size_t removed =
            bucket_sync::PruneDownloadedFilesReport(config).removed;
        if (removed != 1)
            return Fail("prune removed count");
        if (std::filesystem::exists(root / "addons/a.bin"))
            return Fail("prune left target");
    }

    {
        // Forced runs ignore retries/retry_budget: retryable chunk errors keep
        // retrying until success (retries=0 would normally fail after one try).
        const auto retry_root = std::filesystem::temp_directory_path() /
                                ("bucket_sync_retry_" + std::to_string(std::rand()));
        std::filesystem::create_directories(retry_root);
        bucket_sync::SyncConfig retry_config = config;
        retry_config.options.root = retry_root;
        retry_config.options.download.retries = 0;
        retry_config.options.download.retry_backoff_ms = 1;
        retry_config.options.download.retry_backoff_max_ms = 1;
        retry_config.options.download.retry_budget_seconds = 0;
        retry_config.files = {entry};

        FlakyBackend flaky;
        flaky.content = content;
        flaky.failures = 3;
        bucket_sync::ProgressTracker retry_progress;
        bucket_sync::CancellationToken retry_token;
        bucket_sync::ChunkedDownloader retry_downloader(
            flaky, retry_config, retry_progress, retry_token, {}, true, nullptr,
            TestOwnership(retry_config));
        const auto retry_result = retry_downloader.Run();
        if (!retry_result)
            return Fail(
                ("forced retry: " + retry_result.error().Format()).c_str());
        if (ReadAll(retry_root / "addons/a.bin") != content)
            return Fail("forced retry content");

        // Stat is retried too: a transient stat failure must not abort a
        // forced run.
        const auto stat_root = std::filesystem::temp_directory_path() /
                               ("bucket_sync_stat_" + std::to_string(std::rand()));
        std::filesystem::create_directories(stat_root);
        bucket_sync::SyncConfig stat_config = retry_config;
        stat_config.options.root = stat_root;
        FlakyBackend stat_flaky;
        stat_flaky.content = content;
        stat_flaky.stat_failures = 2;
        bucket_sync::ProgressTracker stat_progress;
        bucket_sync::CancellationToken stat_token;
        bucket_sync::ChunkedDownloader stat_downloader(
            stat_flaky, stat_config, stat_progress, stat_token, {}, true,
            nullptr, TestOwnership(stat_config));
        const auto stat_result = stat_downloader.Run();
        if (!stat_result)
            return Fail(
                ("forced stat retry: " + stat_result.error().Format()).c_str());

        // A permanent error still aborts a forced run instead of looping.
        const auto fatal_root = std::filesystem::temp_directory_path() /
                                ("bucket_sync_fatal_" + std::to_string(std::rand()));
        std::filesystem::create_directories(fatal_root);
        bucket_sync::SyncConfig fatal_config = retry_config;
        fatal_config.options.root = fatal_root;
        FlakyBackend fatal;
        fatal.content = content;
        fatal.fatal = true;
        bucket_sync::ProgressTracker fatal_progress;
        bucket_sync::CancellationToken fatal_token;
        bucket_sync::ChunkedDownloader fatal_downloader(
            fatal, fatal_config, fatal_progress, fatal_token, {}, true, nullptr,
            TestOwnership(fatal_config));
        const auto fatal_result = fatal_downloader.Run();
        if (fatal_result)
            return Fail("unrecoverable error accepted");
        if (fatal_result.error().Format().find("unrecoverable") ==
            std::string::npos)
            return Fail(("unrecoverable error not reported: " +
                         fatal_result.error().Format())
                            .c_str());

        std::error_code retry_ec;
        std::filesystem::remove_all(retry_root, retry_ec);
        std::filesystem::remove_all(stat_root, retry_ec);
        std::filesystem::remove_all(fatal_root, retry_ec);
    }

    if (const int remote_rc = RunRemoteTests(); remote_rc != 0)
        return remote_rc;

    std::error_code ec;
    std::filesystem::remove_all(root, ec);
    std::cout << "downloader tests passed\n";
    return 0;
}
