# Source model refactor (2026-12-07)

Goal: make the sync pipeline ready for object keys, gamemaps URLs and Steam
Workshop items/collections without overloading one string field or one
storage-oriented interface.

## 1. Domain model

```cpp
struct ObjectKey { std::string value; };
struct RemoteUrl { std::string value; RemoteKind kind; };
using Source = std::variant<ObjectKey, RemoteUrl>;

enum class DestinationKind { File, Directory };
struct Destination {
    std::filesystem::path path;   // relative to SyncOptions::root
    DestinationKind kind;
    bool renamed;
};
```

`SyncEntry` now stores `Source source` and `Destination destination` instead of
`std::string key` + `path dest` + `bool renamed`. The downloader dispatches on
the variant: object keys use the storage backend, URL entries are resolved by
`RemoteResolver` into `FetchPlan` parts and read through `HttpByteSource`
(see [REMOTE-SOURCES.md](REMOTE-SOURCES.md)).

Config parsing already accepts `url = "https://www.gamemaps.com/details/..."`
and `steamcommunity.com/sharedfiles/filedetails/?id=...`; host allow-listing and
`RemoteKind` detection happen in `LoadSyncMap`. Both `key` and `url` are
rejected on the same entry.

## 2. Error and resource model

- New/changed APIs return `Result<T>` (`tl::expected`):
  - `ChunkedDownloader::Run() -> Result<void>`
  - `ArchiveExtractor::Finish() -> Result<void>`
- `bool + std::string&` remains only on the older interfaces that are on the
  gradual migration list (`LoadConfig`, `StorageBackend`, `StateStore`,
  `CleanupPartialFiles`, `PruneDownloadedFiles`).
- `UniqueFd` lives in `include/bucket_sync/unique_fd.h`; the downloader and
  archive writer no longer pair raw `open`/`close`.
- Threads: `ArchiveExtractor` keeps a dedicated `std::jthread` and a bounded
  queue; the downloader worker never touches SourceMod APIs.

## 3. Remote layer (implemented)

The resolver port is now concrete and injected into the downloader:

```cpp
struct FetchPart { std::string url, filename; uint64_t size; bool size_known;
                   std::vector<HttpHeader> headers; };
struct FetchPlan { std::string name; std::vector<FetchPart> parts; };

class RemoteResolver {
    virtual Result<FetchPlan> Resolve(const RemoteUrl &, const CancellationToken &) = 0;
    virtual HttpTransport *Transport() { return nullptr; }
};
```

- `bucket_sync_http_curl` owns the libcurl transport (static 32-bit) behind
  the `bucket_sync_http` port; it is optional
  at build time and the factory reports the limitation.
- `bucket_sync_remote` implements Steam Workshop (`GetCollectionDetails` +
  batched `GetPublishedFileDetails`) and the best-effort gamemaps page/login
  flow. JSON stays in this target; the plugin never parses it.
- `ChunkedDownloader` takes an optional `RemoteResolver*`, expands a plan into
  per-part `WorkItem`s, and uses `HttpByteSource` range reads. Collection
  entries require a directory `dest`; each child commits independently.
- Credentials stay in `RemoteConfig` (`[remote.*]`), are never logged, and are
  not exposed through any native/command.

## 4. Deliberate non-goals in this slice

- No SourceMod/plugin credential API.
- No external `curl`/`zstd`/`tar` process; both are linked libraries.
- No plugin-side JSON parsing.
- No raw `char*` ownership; all new strings are `std::string`/`string_view`.
- No Steam web login: the public Web API is used; `anonymous = false` requires
  an API key. `[remote.steam] username/password` are reserved.

## 5. Verification

- `clang++-strict`, C++20, 32-bit:
  - `bucket_sync_config_tests` (remote URL parsing, `[remote.*]`, key/url
    exclusivity, https-only bases)
  - `bucket_sync_remote_tests` (Steam item/collection JSON, batching, API key,
    gamemaps HTML/login, HTTP byte source)
  - `bucket_sync_downloader_tests` (remote plan -> files, collection dest
    rules, resolution retry/forced/cancel, clean/prune)
  - archive tests (tar.zst/tar.gz/bare .zst + clean/prune)
- 32-bit strict suite with `BUCKET_ENABLE_HTTP=ON` (real static
  libcurl/OpenSSL linked): 16/16 tests pass.
- Offline end-to-end smoke with the real transport: HTTPS POST
  `GetCollectionDetails` -> child -> `GetPublishedFileDetails` -> plan ->
  `HttpByteSource` size/range reads against a local TLS server.
- Extension build with HTTP: GLIBC 2.36 OK, ABI OK, no new `NEEDED` entries.
- Live Steam/gamemaps calls could not be validated from this build network
  (GitHub/Steam endpoints reset or time out); resolution logic is covered by
  the offline server and scripted fake transport.
