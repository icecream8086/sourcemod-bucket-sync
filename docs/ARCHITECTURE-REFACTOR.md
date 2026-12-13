# Architecture refactor: one config, one download pipeline

Status: phase 1 merged; phase 2 (single sequential pipeline) is the next code
change. This document records the duplication that caused the recent bugs and
the target shape so future changes do not reintroduce a second source of truth.

## Problems found

1. **Two remote config types.**
   `RemoteConfig` (parsed TOML) and `RemoteOptions` (resolver runtime) mirrored
   the same Steam/gamemaps fields. The extension copied every field by hand;
   a new field could be parsed but silently not passed to the resolver.
   `details_api` was even represented as two booleans plus an enum conversion.
2. **Settings scattered across layers.**
   The archive queue was hard-coded in `archive.cpp`, the range buffer was
   capped at 1 MiB in `downloader.cpp`, and target/staging names were derived
   independently in several places.
3. **Two download paths.**
   `DownloadFile` owns a parallel chunk engine (bitmap/resume/retry), while
   `DownloadArchive` owns a second sequential range loop plus extraction and
   publish. Shared concerns (range retry, progress, cancellation, state) are
   reimplemented in both.
4. **`WorkItem` is a second download spec.**
   `FetchPart` + `SyncEntry` + state identity are recombined into `WorkItem`
   inside the downloader, which hides ownership rules from config validation.

## Target

```
SyncConfig  (single parsed/runtime config truth)
  ├─ SyncOptions       all download/archive tuning
  ├─ StorageConfig
  ├─ RemoteConfig      directly passed to resolver (no mirror)
  └─ SyncEntry[]       inputs/dest/mode

DownloadJob (one spec)
  source: ByteSource
  target: path
  sink:   FileSink | ArchiveSink
  state identity + expected digest
```

One sequential engine:

```
read range -> retry/backoff -> bytes -> sink.consume()
                                  -> progress/cancel
sink.finish() -> publish / atomic rename
```

Parallel normal-file chunks can remain a strategy of `FileSink`, but retry,
backoff, cancellation and progress live in one place.

## Streaming ownership

Object storage streaming must be owned by **OpenDAL**, not by a second
range/chunk implementation in the downloader. OpenDAL's blocking reader already
provides concurrent range prefetch, chunk sizing and seek:

```cpp
struct ByteStream {
    virtual Result<std::size_t> Read(std::span<std::byte>) = 0;
    virtual ~ByteStream() = default;
};

class StorageBackend {
    virtual std::unique_ptr<ByteStream> OpenReader(
        std::string_view key, const ReaderTuning&) = 0;
};
```

- `ReaderTuning` is derived from `DownloadOptions`:
  - `concurrent = threads`
  - `chunk = chunk_size`
  - `prefetch = buffer_chunks`
- `BackendByteSource::OpenStream()` wraps `opendal_operator_reader_with` /
  `opendal_reader_read`; `opendal_reader_free` is RAII.
- The downloader does **not** implement parallel range scheduling for object
  storage anymore; OpenDAL owns retry/prefetch/seek there.
- `transport=direct` uses `ByteSource::OpenStream()`; `transport=ranged` remains
  only for sources that cannot stream and for explicit resume diagnostics.
- Archive streaming: OpenDAL reader → `ArchiveSink` → `ArchiveExtractor`; no
  intermediate full-body buffer.
- HTTP URL sources use the HTTP stream adapter (OpenDAL's HTTP service is not
  linked; adding it would be a separate feature). Object keys never use curl.
- If OpenDAL reader symbols are unavailable in the loaded
  `libopendal_c.so`, `direct` fails clearly; `auto` may use ranged, and the
  actual choice is logged. No silent fallback in `direct` mode.

The current `ReadRange`/manual chunk engine stays temporarily for `ranged` and
for sources without a reader; phase 2C replaces the primary path.

## Phase 1 (merged)

- Deleted the duplicate `RemoteOptions`; `RemoteConfig` is now the only type.
- `details_api` is a single `SteamDetailsApi` enum in `config.h`; the extension
  passes `config.remote` directly to `MakeRemoteResolver`.
- `archive_queue_bytes` is a `[sync]` setting; `ArchiveExtractor` takes the
  queue size from it.
- Archive range buffer uses `chunk_size`; the hidden 1 MiB cap is gone.
- Defaults live in one place per concept (`SyncOptions`, `RemoteConfig`), not
  in the extension mapping.

## Phase 1.5 (merged)

- `TargetPolicy` is the only path/staging/merge/state-key authority; planning,
  extraction, clean, prune and publish use it.
- `DownloadJob` moved to `download/job.h`; the private `WorkItem` model is gone.
- `ByteSink` exists; `ArchiveSink` owns hash/progress/libarchive feed for the
  OpenDAL direct path.
- `SequentialCopy` is the single pull loop used by direct and ranged archive
  streams; target publication is unified in `FinishArchive`.
- `FileSink` owns `.part` writes, resume-prefix hashing and progress; after-mode
  archives use it with `SequentialCopy`.
- `StorageBackend::OpenReader` delegates object streaming to OpenDAL
  (`opendal_operator_reader_with`), not to a curl/range loop.

## Phase 2 (next)

1. Introduce `DownloadJob`/`ByteSink` in `downloader.h`; move `WorkItem` and
   `FetchPart` recombination into a single `BuildJobs` step.
2. Add `ByteStream`/`StorageBackend::OpenReader` using OpenDAL
   `opendal_operator_reader_with`; map `threads/chunk_size/buffer_chunks` to
   OpenDAL `concurrent/chunk/prefetch`.
3. Implement `SequentialDownload(source, sink, options)` with two strategies:
   `OpenDAL reader` for object keys, HTTP stream adapter for URL sources; then
   migrate `DownloadArchive`.
4. Make `ArchiveExtractor` a sink-only extraction primitive: constructor takes
   destination + queue; no policy about target naming, idempotency or publish.
5. Move `ArchiveStagingPath`, archive-stem naming and target normalization into
   one `TargetPolicy` used by build/clean/prune/idempotency.
6. Delete duplicated retry/backoff/error classification once both paths use the
   engine.

`Direct` means “one stream, no range loop”; for object keys that stream is
OpenDAL's reader, not a curl callback. `Ranged` is the compatibility/seek path.

## Invariants

- No second runtime copy of config fields.
- Every tunable is read from `SyncOptions`/`RemoteConfig`; no hidden 1 MiB/4 MiB
  constants in a second layer.
- `dest`, staging, manifest and prune must use the same `TargetPolicy`.
- No destructive operation may receive a raw `remove_all(dest)` for a shared
  addons/cfg directory.
