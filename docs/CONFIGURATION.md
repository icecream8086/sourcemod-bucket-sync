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
retries = 3
retry_backoff_ms = 1000
slow_chunk_ms = 30000
stall_seconds = 120

[storage]
type = "s3"                   # or "webdav"
endpoint = "https://<account>.r2.cloudflarestorage.com"
region = "apac"
bucket = "example"
path_style = true
timeout_seconds = 120
io_timeout_seconds = 60
access_key = "${BUCKET_ACCESS_KEY}"
secret_key = "${BUCKET_SECRET_KEY}"
```

- Explicit TOML values win over environment variables.
- `${VAR}` is expanded from the environment; missing variables are an error.
- `chunk_size * buffer_chunks` is capped at 512 MiB for the 32-bit process.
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
```

### `dest` rules

| `dest` | Semantics |
|---|---|
| omitted | `left4dead2/addons/<key basename>`, **overwrite** |
| directory ending `/` | directory + `<key basename>`, **overwrite** |
| basename equal to `key` | **overwrite** |
| basename different | **rename** (old file is not deleted) |

`dest` is relative to the srcds root. `..` escapes are rejected. `%XX` in
`dest` is URL-decoded by default; set `filename_encoding = "raw"` to keep it
literal.

### Allowed entry keys

- `key` — raw object key; do not write `http://` / `s3://` URLs;
- `dest` — optional local path/directory;
- `sync` — default `true`; `false` keeps the entry but skips it;
- `sha256` — optional 64-hex strong check.

Download parameters (`chunk_size`, `threads`, `buffer_chunks`, `retries`) are
**not** allowed per entry; put them in `[sync]`.

## Object key encoding

- `key_encoding = "raw"` (default): OpenDAL performs HTTP escaping. Write
  spaces/Chinese directly.
- `key_encoding = "url"`: decode `%XX` once before handing the key to OpenDAL.
  Do not enable this for literal `%` keys.
- `filename_encoding = "url"` (default): decode `%XX` in `dest` filenames.

## Prune

`sync prune [dest]` deletes the local **dest** file, not the object key.
A renamed entry (`dest` basename != `key` basename) is pruned by its `dest`.

## Secrets

Keep credentials in environment variables (`BUCKET_ACCESS_KEY`,
`BUCKET_SECRET_KEY`) or a deployment-managed TOML. Do not commit them.
