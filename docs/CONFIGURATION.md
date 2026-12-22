# Configuration

Two files:

- `addons/sourcemod/configs/bucket_sync.toml` — backend + download tuning;
- `addons/sync_map.toml` — object key → local file mapping.

The root is fixed to the **srcds run directory** (the directory containing
`srcds_linux`, e.g. `/home/container`), not `left4dead2/` and not `addons/`.

## `bucket_sync.toml`

```toml
[sync]
map = "left4dead2/addons/sync_map.toml"
key_encoding = "raw"          # OpenDAL escapes object keys for HTTP
filename_encoding = "url"     # decode %20 in dest filenames
threads = 2
chunk_size = 8388608
buffer_chunks = 8
idle_seconds = 120
extract = "auto"              # auto | stream | after | none
extract_into_subdir = false   # true: publish under dest/<archive-stem>/
archive_queue_bytes = 4194304 # archive producer/consumer queue
remote_anonymous = true       # try public pages/OpenAPI before accounts
retries = 6
retry_backoff_ms = 500
retry_backoff_max_ms = 30000
retry_budget_seconds = 180
consecutive_failures = 8
slow_chunk_ms = 30000
stall_seconds = 120

[storage]
type = "s3"                   # or "webdav"
endpoint = "https://<account>.r2.cloudflarestorage.com"
region = "apac"
bucket = "example"
path_style = true
timeout_seconds = 30
io_timeout_seconds = 30
access_key = "${BUCKET_ACCESS_KEY}"
secret_key = "${BUCKET_SECRET_KEY}"

[remote]
user_agent = "bucket-sync/1.0"   # optional; browser-like default otherwise

[remote.gamemaps]
base_url = "https://www.gamemaps.com"
username = "${GAMEMAPS_USER}"
password = "${GAMEMAPS_PASS}"

[remote.steam]
api_base = "https://api.steampowered.com"
details_api = "publishedfileservice"  # legacy cannot return required items
api_fallbacks = ["https://steam-api-proxy.example.workers.dev"]
failover_after = 3               # 0 = off; retryable failures before switching
api_key = "${STEAM_API_KEY}"     # required for IPublishedFileService
# username/password are reserved for a future Steam web fallback and are not
# used by the public Web API.
```

- Explicit TOML values win over environment variables.
- `${VAR}` is expanded from the environment; missing variables are an error.
- `chunk_size * buffer_chunks` is capped at 512 MiB for the 32-bit process.
- `idle_seconds` is the delay line: `sync` and `sync start -- <selector>` wait this long after
  the last real player leaves before they may start; a player joining during
  the wait aborts the pending start. `sync start --force` ignores it.
- `extract` is the default archive mode for entries that do not set their own
  `extract`; see [Archive extraction](#archive-extraction).
- Download tuning lives **only** here; per-entry overrides are rejected.

## `sync_map.toml`

```toml
[[files]]
key = "maps/c1m1_hotel.vpk"
dest = "left4dead2/addons/c1m1_hotel.vpk"
sync = true
# sha256 = "..."                 # optional strong check

[[files]]
key = "maps/stu_campus_08.vpk"   # dest omitted
                                 # -> left4dead2/addons/stu_campus_08.vpk

[[files]]
key = "maps/original.vpk"
dest = "left4dead2/addons/renamed.vpk"

[[files]]
key = "packs/foo.tar.zst"
dest = "left4dead2/addons/foo/"
extract = "auto"                 # optional per-entry override

[[files]]
url = "https://www.gamemaps.com/details/36516"
dest = "left4dead2/addons/c1m1_hotel.zip"

[[files]]
url = "https://steamcommunity.com/sharedfiles/filedetails/?id=3830961032"
dest = "left4dead2/addons/workshop/"
```

### `dest` rules

| `dest` | Semantics |
|---|---|
| omitted | `left4dead2/addons/<key basename>`, **overwrite** |
| directory ending `/`, `extract = none` | directory + `<key basename>`, **overwrite** |
| directory ending `/`, `extract != none` | target directory for the extracted tree |
| basename equal to `key` | **overwrite** |
| basename different | **rename** (old file is not deleted) |

`dest` is relative to the srcds root. `..` escapes are rejected. `%XX` in
`dest` is URL-decoded by default; set `filename_encoding = "raw"` to keep it
literal.

### Allowed entry keys

- `key` — raw object key; do not write `http://` / `s3://` URLs;
- `url` — gamemaps detail or Steam Workshop URL; mutually exclusive with `key`;
- `dest` — optional local path/directory;
- `sync` — default `true`; `false` keeps the entry but skips it;
- `sha256` — optional 64-hex strong check (of the archive bytes for archives);
- `extract` — optional `auto` / `stream` / `after` / `none`, overrides
  `[sync].extract`; ignored for `url` entries.

Download parameters (`chunk_size`, `threads`, `buffer_chunks`, `retries`) are
**not** allowed per entry; put them in `[sync]`.

## Archive extraction

| suffix | `auto` default | behavior |
|---|---|---|
| `.tar.zst` | `stream` | decompress while downloading; the tar tree is extracted recursively |
| `.zst` | `stream` | decompress while downloading as a single file; name is the key without `.zst` |
| `.gz`, `.tar.gz` | `after` | download and verify first; `.tar.gz` is recursive, a bare `.gz` yields a single file |
| `.zip` | `none` | not extracted; explicit `stream`/`after` is a config error |

- `stream` is only valid for sequential suffixes (zstd and gzip).
- `after` works for zstd and gzip; `zip` is not supported and is a config error.
- `none` keeps the archive as a regular file; `dest` must be a file path.
- Any mode other than `none` requires `dest` to end with `/`.
- Extraction writes into a staging directory next to `dest`; only a fully
  downloaded, verified and extracted archive is published. Publishing merges
  into `dest` with per-file atomic replacement, so unrelated files stay.
- Absolute paths, `..` escapes, symlinks and hardlinks inside an archive fail
  the whole entry; nothing outside the staging directory is written.
- Extracted `.vpk` files are structurally validated before publish, exactly
  like a directly downloaded VPK; a bad VPK fails the whole tree.
- `[sync].extract_into_subdir = true` publishes an archive under
  `dest/<archive-stem>/` instead of directly into `dest/`. The stem drops
  `.tar.zst`, `.tar.gz`, `.zst`, `.gz` or `.tgz`. Default `false` keeps the old
  layout. Idempotent archive records, staging cleanup and `sync prune` use the
  same computed target; switching the switch does not delete old-layout files.
- `[sync].archive_queue_bytes` is the bounded producer/consumer queue between
  the range reader and libarchive. The compressed range buffer follows
  `chunk_size`; there is no second hidden 1 MiB cap.
- `stream` keeps no compressed bytes, so a failed run restarts from byte 0;
  `after` keeps `.part` plus a `.part.meta` sidecar (label, size and backend
  etag/mtime) and resumes only when all three still match; with no backend
  identity it restarts safely.
- `sync clean` removes staging directories; `sync prune` removes the target
  file or the archive's own recorded files. For an archive published into a
  shared directory (`addons/`, `cfg/`, ...), prune only removes files recorded
  from the extraction staging tree; unrelated files survive. Without a
  managed manifest it refuses to delete a shared archive target. Use
  `extract_into_subdir = true` for a dedicated directory.

## Remote sources (best effort)

Supported hosts only: `www.gamemaps.com/details/<id>` and
`steamcommunity.com/sharedfiles/filedetails/?id=<id>` (the `workshop/filedetails`
form and `steam://url/CommunityFilePage/<id>` are also accepted).

- `remote_anonymous = true` (default):
  - Steam uses the public Web API without login; `[remote.steam].api_key` is
    optional and only raises rate limits.
  - gamemaps fetches the public detail page; if it is a login wall and
    `[remote.gamemaps]` credentials are configured, one best-effort form login
    is attempted (cookies are kept for the follow-up request).
- `remote_anonymous = false`: Steam requires `[remote.steam].api_key`;
  gamemaps requires credentials. Missing credentials fail that entry clearly.
- `[remote] user_agent` overrides the browser-like default; `api_base` /
  `base_url` override the endpoints (https only, trailing `/` trimmed).
- `[remote.steam].details_api` selects the details endpoint:
  - `legacy` (default): `GetPublishedFileDetails`; no `children`, so required
    items cannot be detected.
  - `publishedfileservice`: `IPublishedFileService/GetDetails` with
    `includechildren=true`; returns `file_type` and `children`, enabling
    required-item-first resolution. This endpoint normally needs `api_key`, or
    a proxy that injects its own key.
  - `steamworkshopdownloader`: third-party details provider
    (`POST /api/details/file`, JSON array). It returns compatible fields
    (`file_type`, `children`, `file_url`) but is not a Steam Web API
    wire-compatible proxy; no key is needed. It is an explicit degraded
    channel with no SLA.
- `degraded_fallback = "steamworkshopdownloader"` (only with
  `details_api=publishedfileservice`) uses that third-party provider only after
  the official/proxy details chain fails. It is resolution-only: the returned
  `file_url` still downloads directly from the CDN. The API key is never sent
  to it; failures are logged and never cached/faked.
- A normal item's `children` are required items and are resolved recursively
  before the item. A collection (`file_type=2`) uses `children` as members.
  Missing/deleted required items fail the parent; collection members that are
  deleted are skipped with a warning. Symmetric/cyclic required-item edges are
  cut and deduplicated with one warning (Steam's required-item graph can list
  siblings/parent as children), so each item is still downloaded once.
- `[remote.steam].api_fallbacks` / `failover_after` are a resolution-only
  failover chain. Each entry is a **base URL** (e.g.
  `https://proxy.example.com`), not a full API endpoint; the resolver appends
  `/ISteamRemoteStorage/...` or `/IPublishedFileService/...`. A third-party
  endpoint with a different schema (for example
  `steamworkshopdownloader.io/api/details/file`) is not a drop-in fallback.
  Each fallback must implement the selected Steam Web API paths. After `failover_after` consecutive retryable failures the resolver
  switches to the next proxy and logs a warning; 404/401/403, `result=9`,
  invalid JSON and cancellation never switch. `file_url` downloads still go
  directly to the CDN, never through the proxy. An `api_key` is sent only to
  `api_base`; each fallback proxy must hold its own upstream credential.
- Resolution can fail (page change, login wall, rate limit, Cloudflare); the
  entry is marked failed and the reason is logged. No success guarantee.
- Steam collections expand through `GetCollectionDetails` +
  `GetPublishedFileDetails` (legacy) or a single
  `IPublishedFileService/GetDetails` graph (`publishedfileservice`, batched,
  100 ids per request). Each child is one download; a failed child does not
  delete children that already completed. Required items are emitted before
  the item that depends on them.
  A collection `dest` must end with `/`; a single item may target a file or a
  directory. Names are sanitized to one path component.
- gamemaps yields a zip; it is stored as a file and not auto-extracted. A
  future manual `sync unzip <dest|key>` command will extract it.
- `sha256`, if set, is checked against every downloaded part.
- `extract` does not apply to `url` entries.
- Resolution/downloads use the same chunk pipeline as object keys, including
`.part`, resume digests, `sync clean` and `sync start --force` (forced runs keep
  retrying retryable resolution errors and are not interrupted by player joins).
- Credentials and SigV4 stay in this file/environment: the SourcePawn plugin
  never reads, prints or caches them, and no command accepts login arguments.

## Object key encoding

- `key_encoding = "raw"` (default): OpenDAL performs HTTP escaping. Write
  spaces/Chinese directly.
- `key_encoding = "url"`: decode `%XX` once before handing the key to OpenDAL.
  Do not enable this for literal `%` keys.
- `filename_encoding = "url"` (default): decode `%XX` in `dest` filenames.

## Prune

`sync prune [dest]` deletes the local **dest** file, not the object key.
A renamed entry (`dest` basename != `key` basename) is pruned by its `dest`.
Entries disabled with `sync = false` are skipped by prune: `sync=false` means
"do not download and do not prune"; `sync clean` still cleans their partial
sidecars according to the existing clean contract.
Extraction entries remove only objects recorded in the committed archive
manifest; unrelated files in a shared `addons/`/`cfg/` directory are preserved.
If there is no complete, identity-matched manifest, prune refuses to delete an
archive target and reports the reason; a dedicated dest does not bypass the
manifest rule. Staging directories are left to `sync clean`.

## Secrets

Keep credentials in environment variables (`BUCKET_ACCESS_KEY`,
`BUCKET_SECRET_KEY`) or a deployment-managed TOML. Do not commit them.
Remote HTTPS uses the system CA store; a private CA can be supplied with
`BUCKET_TLS_CA_BUNDLE=/path/to/ca.pem` (verification is never disabled).
