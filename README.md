# sourcemod-bucket-sync

[![CI](https://github.com/icecream8086/sourcemod-bucket-sync/actions/workflows/ci.yml/badge.svg)](https://github.com/icecream8086/sourcemod-bucket-sync/actions/workflows/ci.yml)

SourceMod extension + plugin that syncs addon assets from object storage
(Cloudflare R2 / S3 / WebDAV) **only while the server is empty**.

Built for L4D2, but the sync map is asset-agnostic: VPK, BSP, materials,
configs and other files all use the same `key -> dest` rules.

Current release: **1.0.2-alpha**.

## How it works

```mermaid
flowchart LR
    R2[(R2 / S3 / WebDAV)] -->|OpenDAL| EXT[bucket_sync extension]
    MAP[sync_map.toml] --> EXT
    CFG[bucket_sync.toml] --> EXT
    EXT -->|chunked + SHA-256| LOCAL[addons / game files]
    EXT -->|async log| LOG[bucket_sync.log]
    STATE[state manifest] <--> EXT
```

The extension runs config, download, clean and prune work on a bounded worker
pool. The game thread only submits events and reads lock-free progress.

## Features

- S3-compatible and WebDAV backends through OpenDAL C;
- resumable chunk downloads with a fixed 32-bit memory budget;
- chunk SHA-256 sidecars: bitmap bits are never trusted without re-hashing;
- full-file SHA-256 + structural VPK validation before atomic rename;
- idempotent state manifest: repeated `sync` skips unchanged files;
- overwrite vs rename destination semantics;
- config is re-read on every `sync` command;
- two progress bars (`overall` + current file), `sync watch status`;
- no SourceMod/engine calls from worker threads;
- destructive `sync resetconf` gated by an exact phrase.

## Platform

| Component | Linux | Windows |
|---|---|---|
| SourcePawn plugin `bucket_sync.smx` | ✅ | ✅ |
| Extension `.so` (32-bit i386) | ✅ | ❌ not yet |
| Host tests | ✅ | ⚠️ POSIX tests excluded |

Windows currently ships the plugin/config package; the extension port is
tracked in [docs/PLATFORM.md](docs/PLATFORM.md).

## Quick install (Linux)

1. Copy the release `addons/` directory into `left4dead2/`.
2. Edit `addons/sourcemod/configs/bucket_sync.toml` (storage + credentials).
3. Edit `addons/sync_map.toml` (what to sync).
4. Restart, then check:

```text
sm exts list
sm plugins info bucket_sync
```

Keep `libopendal_c.so` next to the extension.

## Commands

```text
sync                         reread config; honour the idle delay line, then sync when empty
sync force                   console only; run the whole queue to completion
sync map <key|file[,..]>     sync selected entries
sync cancel | stop           cancel and keep partials
sync clean [key]             remove .part/.bitmap/.sha256/.durable
sync prune [dest]            remove target files by dest
sync status [key]            overall + current-file progress bars
sync watch status            poll status every 2s
sync watch stop | off        stop polling
sync reload                  reread config only
sync resetconf yes do as i say  reset config templates (destructive)
sync help                    full command contract
```

Full reference: [docs/COMMANDS.md](docs/COMMANDS.md). The idle delay line and
the forced run are specified in
[docs/BUCKET-SYNC.feature](docs/BUCKET-SYNC.feature) and implemented by the
plugin/extension.

## Documentation

| Document | Purpose |
|---|---|
| [minman.md](minman.md) | Origin story + minimal usage manual |
| [docs/CONFIGURATION.md](docs/CONFIGURATION.md) | Complete TOML contract |
| [docs/COMMANDS.md](docs/COMMANDS.md) | Commands and arguments |
| [docs/BUILDING.md](docs/BUILDING.md) | Host tests, extension, packages |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Runtime/data-flow design |
| [docs/DOWNLOAD-INTEGRITY.md](docs/DOWNLOAD-INTEGRITY.md) | Resume and VPK integrity |
| [docs/ARCHIVE-STACK.md](docs/ARCHIVE-STACK.md) | Frozen archive stack (libarchive/zstd/zlib) |
| [docs/REMOTE-SOURCES.md](docs/REMOTE-SOURCES.md) | gamemaps + Steam Workshop resolution, HTTP stack |
| [docs/CRASH-CONSISTENCY.md](docs/CRASH-CONSISTENCY.md) | Crash model |
| [docs/PLATFORM.md](docs/PLATFORM.md) | Linux/Windows support |
| [docs/STATE-MODEL.md](docs/STATE-MODEL.md) | Event queue + idempotency |
| [AGENTS.md](AGENTS.md) | Contributor/DoD checklist |

## Tools

| Script | Purpose |
|---|---|
| [tools/dump_triage.py](tools/dump_triage.py) | Local triage of Accelerator dumps: removes the engine `crash`-command test dumps, keeps real crashes ([usage](tools/README.md)) |
| [tools/scene_scan.py](tools/scene_scan.py) | Offline "Scenes" string-table size estimate for a map or VPK ([usage](tools/README.md)) |

## Build

```bash
cmake -S . -B build -G Ninja -DTEMPLATE_BUILD_EXTENSION=OFF
cmake --build build
ctest --test-dir build --output-on-failure
```

Extension/package instructions: [docs/BUILDING.md](docs/BUILDING.md).

## License

GPL-3.0. Vendored libraries retain their upstream licenses; see
[third_party/README.md](third_party/README.md).
