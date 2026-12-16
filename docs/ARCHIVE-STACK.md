# Archive stack (frozen 2026-12-07)

Decision: the extension reads archives through a **statically linked**
libarchive stack. No external `zstd`/`tar`/`unzip` process and no OS pipe is
used for extraction.

| Component | Version | License | Role |
|---|---|---|---|
| libarchive | 3.8.11 | BSD-2-Clause | tar / tar.zst / gz / tar.gz / zip reader |
| zstd | 1.5.7 | BSD-3-Clause | zstd filter and bare `.zst` stream |
| zlib | 1.3.1 | zlib | gzip filter |

The libraries are built for **i386** in `containers/build/Containerfile` and
installed under `/opt/archive-deps` (headers in `include/`, static archives in
`lib/`). The extension links `libarchive.a`, `libzstd.a` and `libz.a`; the
result keeps the existing `NEEDED` set (no new `.so`).

## Format mapping

| suffix | libarchive configuration | mode |
|---|---|---|
| `.tar.zst` | tar format + zstd filter | stream while downloading |
| `.zst` | raw format + zstd filter | stream while downloading |
| `.tar.gz` | tar format + gzip filter | after download |
| `.gz` | raw format + gzip filter | after download |
| `.zip` | zip format | after download / manual `sync unzip` |

`archive_read_support_format_raw()` must be enabled for bare `.gz`/`.zst`;
without it libarchive cannot open single-file compressed streams.

## Streaming API

`bucket_sync::ArchiveExtractor` is push-based:

```cpp
ArchiveExtractor extractor(staging_dir, "single-file-name"); // raw .zst/.gz only
extractor.Feed(downloaded_bytes);   // repeatedly, bounded 4 MiB queue
extractor.Finish(error);            // EOF + join
```

A dedicated extraction thread runs libarchive and writes regular files and
directories below the staging directory. Absolute paths, `..`, symlinks,
hardlinks, devices and FIFOs are rejected. Regular files are written with
`pwrite` + `fsync`; the caller publishes the staging directory afterwards.

The 32-bit test covers `tar.zst`, `tar.gz`, bare `.zst`/`.gz`, a `../` escape,
a symlink entry and an interrupted `after` download that resumes.

## Downloader integration

`SyncEntry::extract` is resolved while parsing `sync_map.toml`:

| config | effect |
|---|---|
| `[sync].extract = "auto"` / `ExtractMode::Auto` | zstd → stream, gzip → after, zip/other → none |
| `extract = "none"` | regular file download |
| `extract = "stream"` | sequential read + `ArchiveExtractor::Feed` |
| `extract = "after"` | download to a temporary `.part`, then feed the extractor |

Extraction entries require a `dest` ending in `/`. The reader writes
`<dest>.extract.tmp`; after success `PublishExtracted` publishes it:
a missing target is one atomic directory rename; an existing target gets a
merged tree next to it (unchanged files are hard-linked) and the two directories
are swapped atomically with `renameat2(RENAME_EXCHANGE)`. A failure or crash
before the swap leaves the old target untouched; a crash after it leaves a
complete new tree plus a stale `<dest>.merge.tmp` that `sync clean` removes.
The token is checked again immediately before the exchange, so a cancel that
arrives after the last range read still does not publish. Every extracted
`.vpk` (case-insensitive suffix) is structurally validated before publish, just
like a directly downloaded VPK; a bad VPK fails the whole tree and leaves the
old target untouched. `after` keeps
`<dest>.extract.tmp.part` plus a `.meta` sidecar (source label, total size and
the backend identity: OpenDAL etag/mtime). Resume requires all three to match;
a missing identity (backend without etag/mtime) or any mismatch restarts from
byte 0. `stream` has no compressed bytes to keep, so it also restarts at 0.
`sync clean` removes staging, the merge directory, the temporary archive and
its sidecar; `sync prune` removes only files owned by the archive manifest and
leaves a shared target root in place. Only `extract_into_subdir=true` gives the
archive a dedicated `dest/<stem>` directory; prune still deletes only manifest
objects there and never the whole directory.

After a successful publish, an object manifest is committed separately from
the idempotency state: the complete manifest is written to a temp file before
the target rename, then committed after publish, then the state record is
saved. `sync prune` reads this manifest, not the state record; a missing or
mismatched manifest means zero deletions. Before removing an existing object,
prune also compares its sha256 with the manifest; a mismatch (for example a
crash after a new target publish but before manifest commit) refuses that
object instead of deleting new content.

Every archive publish places a `.bucket-sync.generation` marker inside the
target tree and records the same generation in each manifest entry. The marker
is not a manifest object and is preserved by prune. Prune refuses the whole
manifest entry when the marker is missing or differs, so an old manifest cannot
delete a newly published target even when a path is reused with identical
bytes or is a directory. A legacy state-only archive record is not migrated
automatically; it is refused until the archive is published again with a
manifest.

Archive cache metadata (`.part.meta`) records `label`, size, identity and the
explicit `state_key`. Clean uses the explicit key for ownership matching; old
three-line object caches fall back to `label`. Group caches are split per
member before an orphan index is removed.

Maintenance code is split into `maintenance.cpp` (prune/clean entry points),
`archive_gc.cpp` (read-only `PlanOrphanArchives` and mutating
`ExecuteOrphanArchivePlan`) and `fs_ops.cpp` (shared sidecar/staging removal
and containment checks). Manifest entry construction and generation assignment
are centralized in `archive_manifest.cpp`.

The state manifest records
`archives[dest] = {key, size, identity, files{relative: {size, sha256}}}`.
The next run probes the source size/identity, then hashes the recorded files:
all entries present and unchanged → no download and no extraction. A missing
or modified file, or a changed source identity, re-downloads and publishes the
whole tree again. `sync prune <dest>` removes only manifest objects and the
manifest entry, so the next run re-resolves/re-downloads.

## Build image

Pinned URLs and SHA-256 values live in
[`containers/build/Containerfile`](../containers/build/Containerfile). The
build uses `-m32 -fPIC`, disables bzip2/lzma/lz4/openssl/xml2/acl/xattr/iconv,
and builds only the library (not `bsdtar`/`bsdcpio`/`unzip`). Rebuild:

```bash
bash scripts/build-image.sh
```

## CMake

| Variable | Default | Meaning |
|---|---|---|
| `BUCKET_ARCHIVE_ROOT` | `/opt/archive-deps` | prefix with the three static archives |
| `BUCKET_ENABLE_ARCHIVE` | `ON` | link `bucket_sync_archive_libarchive` through `bucket_sync_runtime` |

The `bucket_archive` interface target carries include dirs and link order
(`libarchive.a`, `libzstd.a`, `libz.a`). If the prefix is missing and the
extension target is enabled, CMake fails with an actionable error instead of
silently building without archive support.

## Verification

- 32-bit host test `bucket_sync_archive_tests` checks the linked versions and
  round-trips a `tar.zst` and a `tar.gz` through libarchive.
- The extension build still passes `check_glibc` (2.36) and `check_abi` with
  unchanged `NEEDED` entries.

## Explicitly excluded

- `subprocess.h` / reproc / `popen` and external `zstd`/`tar`/`unzip`
- tarparse / tarxx / miniz / minizip-ng / libzip
- a hand-written tar parser
- streaming zip (zip is read after the full download; ZIP64 is handled by
  libarchive)
