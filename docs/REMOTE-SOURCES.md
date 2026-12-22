# Remote sources: gamemaps + Steam Workshop

Status: implemented (2026-12-07). `url` entries in `sync_map.toml` are resolved
by the extension and downloaded through the same chunk pipeline as object keys.

## Boundary

| Layer | Responsibility |
|---|---|
| SourcePawn plugin | selects entries, prints progress; never sees URLs' credentials |
| extension worker | parses TOML, resolves URLs, downloads, extracts |
| `bucket_sync_remote` | URL -> `FetchPlan` (Steam API / gamemaps page) |
| `bucket_sync_http_curl` | libcurl transport behind the `bucket_sync_http` port, cookie jar, TLS |
| `ChunkedDownloader` | ranges, `.part`, digests, retry/forced semantics |

Credentials live only in `bucket_sync.toml` (or `${ENV}` expansion). No command
accepts a login argument and the plugin cannot read `[remote.*]`.

## Supported URLs

- `https://www.gamemaps.com/details/<id>`
- `https://gamemaps.com/details/<id>` (slug suffix allowed)
- `https://steamcommunity.com/sharedfiles/filedetails/?id=<id>`
- `https://steamcommunity.com/workshop/filedetails/?id=<id>`
- `steam://url/CommunityFilePage/<id>`

`key` and `url` are mutually exclusive on one entry. `extract` is rejected for
`url` entries; gamemaps zips stay files until a future `sync unzip`.

## Steam Workshop

Two public Web API calls, no login:

```
POST <api_base>/ISteamRemoteStorage/GetCollectionDetails/v1/
     collectioncount=1&publishedfileids%5B0%5D=<id>

POST <api_base>/ISteamRemoteStorage/GetPublishedFileDetails/v1/
     itemcount=N&publishedfileids%5B0%5D=<id0>&publishedfileids%5B1%5D=<id1>...
```

- Collection detection: `response.collectiondetails[0].result == 1` and a
  non-empty `children` array. Children are ordered by `sortorder` and deduped;
  the collection id itself is excluded.
- Details are fetched in batches of at most 100 ids.
- A single URL first goes through `GetCollectionDetails`; when that returns no
  children it falls back to `GetPublishedFileDetails`.
- `result == 9` means not found. `file_url` must be non-empty; `filename` is
  sanitized to one path component (URLs may end in `/`), `file_size` is a
  decimal string.
- `[remote.steam].api_key` is optional and appended as `key=` when present.
  `remote_anonymous = false` requires the key for Steam entries.
- Resolution-only failover: `api_fallbacks` is a list of Steam-Web-API
  compatible proxies. After `failover_after` consecutive retryable failures
  (timeouts, resets, 429/5xx) the resolver switches to the next base and logs a
  warning; 404/401/403, `result=9`, invalid JSON and cancellation do not switch.
  The proxy sees only `GetCollectionDetails`/`GetPublishedFileDetails`; the
  returned `file_url` is downloaded directly by `HttpByteSource`, so CDN
  traffic never goes through the proxy. An API key is sent only to `api_base`;
  each fallback must hold its own upstream credential. This is an explicit
  operator choice, not an automatic cache/fallback path.
- Each child becomes one `FetchPart`. A collection needs a directory `dest`;
  a single item may target a file or a directory. Filenames that collide inside
  one plan are deduplicated (`name-2.ext`, `name-3.ext`, ...); a duplicate
  target across configured entries is still a hard error.
- The legacy `GetPublishedFileDetails` exposes collection `children` only and
  has no required-item metadata. We never synthesize missing dependencies: list
  them explicitly in the TOML map or mirror them to object storage. A proxy
  only forwards what Steam returns; it cannot invent missing children or file
  URLs.
- Required items are available through
  `IPublishedFileService/GetDetails` (`details_api = "publishedfileservice"`,
  `includechildren=true`) as `children` on a normal item; `file_type=2` means a
  collection, whose `children` are members. Required items are resolved
  recursively and emitted before their parent; a missing/deleted required item
  fails the parent. The legacy `GetPublishedFileDetails` has no `children`, so
  it cannot detect required items.
- Deleted/private collection members (`result=9`, or omitted from the batch)
  are skipped with a warning; a single item returning `result=9` still fails.
  If every child is unavailable the collection fails.
- `steamworkshopdownloader` is an optional third-party **details provider**
  (`POST /api/details/file`, JSON id array). Its fields map to
  `file_type/children/file_url`, but the wire format is not Steam Web API
  compatible, so it is not a member of `api_fallbacks`. Use it explicitly with
  `details_api="steamworkshopdownloader"`, or as
  `degraded_fallback="steamworkshopdownloader"` after the official/proxy details
  chain fails. It is resolution-only, keyless and has no SLA; downloads still
  go directly to the returned CDN `file_url`.
- Single items are resolved every run, so a Workshop `file_url` change is
  detected without a manual prune. A resolve failure aborts the planning phase;
  there is **no automatic cache fallback** (the cached target is left untouched,
  and the operator decides whether to retry or change the config). Collections
  always resolve so their child list stays current.

## gamemaps

- `GET <base_url>/details/<id>` with a browser-like User-Agent.
- The resolver scans `href` values for `/download/`, `download.php` or `.zip`
  and resolves relative links against the effective URL.
- If the page is a login wall, `[remote.gamemaps] username/password` trigger
  one best-effort form login (`_token`/`csrf_token` hidden field, cookie jar is
  kept by the transport) and the detail page is fetched again.
- Cloudflare bot challenges may return 403 regardless of credentials; that is
  reported as a resolution failure. No JS challenge solver is embedded.
- The resolved zip is one `FetchPart` with unknown size; `HttpByteSource`
  probes it with HEAD and falls back to `Range: bytes=0-0` / `Content-Range`
  (Steam's CDN answers HEAD with 404, so this fallback is required).

## Download integration

`RemoteResolver::Resolve()` returns:

```cpp
struct FetchPart { std::string url, filename; uint64_t size; bool size_known;
                   std::vector<HttpHeader> headers; };
struct FetchPlan { std::string name; std::vector<FetchPart> parts; };
```

`ChunkedDownloader` turns each part into a `WorkItem` with an `HttpByteSource`.
`HttpByteSource::ReadRange()` sends `Range: bytes=a-b` plus
`Accept-Encoding: identity`; 206 is validated, 200 is only accepted at offset 0
(server ignored Range), and 416 is a failure (never an EOF marker). `Size()`
accepts a 206 only when `Content-Range` yields the total; a 206 without it is
not allowed to fall back to the one-byte probe body's `Content-Length`.

The downloader treats resolution and size probing like `Stat`: normal runs use
`retries`/`retry_budget_seconds`; forced runs retry retryable errors forever
and stop only on cancellation or an unrecoverable error. Player joins do not
interrupt forced runs (see `COMMANDS.md`). Planning is all-or-nothing: a
resolution error aborts before any download starts, so a bad URL cannot leave a
half-synced collection; targets published by earlier runs are untouched.

State identity for a remote part is `<page-url>#<part-url>` (not the Steam id),
so a changed `file_url` re-downloads; unchanged content is skipped by size +
sha/state. Existing state files from the older part-URL-only format are simply
re-resolved once. A resolve failure never consults this cache: the run aborts
and leaves every target untouched.

## HTTP stack

- libcurl 8.11.1 static, built without LDAP/HTTP2/brotli/zstd/SSH; protocols
  reduced to HTTP(S).
- OpenSSL 3.0.22 `libssl.a`/`libcrypto.a` from Debian 12 `libssl-dev:i386`.
- zlib from `/opt/archive-deps` (same static i386 stack as libarchive).
- Installed to `/opt/http-deps` by `containers/build/Containerfile`; CMake
  `BUCKET_ENABLE_HTTP` / `BUCKET_HTTP_ROOT`.
- No new runtime `.so`: curl/SSL/zlib are linked into
  `bucket_sync.ext.2.l4d2.so`; `check_abi` still requires the same NEEDED set.
- TLS verification stays on. A deployment with a private CA can set
  `BUCKET_TLS_CA_BUNDLE=/path/to/ca.pem`; there is no insecure switch.

## Limits

- Best effort: page layout changes, Cloudflare, rate limits and removed
  workshop items can fail an entry; the failure is logged with the stage and
  aborts planning. There is no automatic fallback: a cached file is only used
  after a successful resolution proves the URL is current.
- Steam Web API exposes one file per item; "multiple URLs per item" is not a
  Steam contract, so the plan has one part per item.
- Anonymous gamemaps access is currently blocked by Cloudflare in tests; the
  resolver still implements the documented page/login flow.
- `sync prune` for a remote directory removes only destinations recorded in
  the state manifest, never the whole shared directory.
