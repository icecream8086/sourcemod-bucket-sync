# minman

A minimal manual for `sourcemod-bucket-sync`: why it exists, what it does, and
how to use it without reading the whole repository.

## Why this exists

Running a community L4D2 server means shipping maps and addon assets that
change often. Uploading large VPKs by hand to every server leads to:

- different servers having different map versions;
- players downloading a map the server no longer has;
- partial uploads that look valid until a map change;
- no cheap way to keep a central, versioned asset source.

Cloudflare R2's APAC free tier is a practical place to keep those objects:
S3-compatible, no egress fee, close enough to Asian players. This project makes
the server pull from that bucket **while it is empty**, so syncing never fights
with live players.

```mermaid
flowchart LR
    A[Map author] -->|upload| R2[(R2 APAC bucket)]
    R2 -->|OpenDAL| S1[Server 1 extension]
    R2 -->|OpenDAL| S2[Server 2 extension]
    S1 -->|atomic replace| L1[addons VPK/BSP]
    S2 -->|atomic replace| L2[addons VPK/BSP]
    M[sync_map.toml] --> S1
    M --> S2
```

## What it guarantees

- only one sync run at a time;
- no downloads while real players are connected (unless `sync start --force`);
- resumable chunks with per-chunk SHA-256;
- full-file SHA-256 and VPK structure validation before replacing a map;
- idempotent state: an unchanged target is skipped;
- config is re-read on every sync command.

## Five-minute setup (Linux)

1. Copy the release `addons/` into `left4dead2/`.
2. Put credentials in the environment:

   ```bash
   export BUCKET_ACCESS_KEY=...
   export BUCKET_SECRET_KEY=...
   ```

3. Edit `addons/sourcemod/configs/bucket_sync.toml`:

   ```toml
   [storage]
   type = "s3"
   endpoint = "https://<account>.r2.cloudflarestorage.com"
   region = "apac"
   bucket = "maps"
   path_style = true

   [sync]
   threads = 2
   chunk_size = 8388608
   ```

4. Edit `addons/sync_map.toml`:

   ```toml
   [[files]]
   key = "maps/c1m1_hotel.vpk"
   # dest omitted -> left4dead2/addons/c1m1_hotel.vpk
   ```

5. Restart and run:

   ```text
   sm exts list
   sync
   sync status
   ```

## Daily use

```text
sync                          sync everything when empty
sync start -- c1m1_hotel.vpk  sync one map
sync status                   two progress bars + per-entry state
sync status --watch           poll every 2s
sync cancel                   stop, keep partial files
sync prune c1m1_hotel.vpk     remove the local target by dest
sync help                     command contract
```

## Version-conflict rules

- Keep one object per map version; upload a new key for a new version.
- Use `dest` when the local filename must differ from the object key.
- `overwrite` (same basename/omitted dest) replaces the local file atomically.
- `rename` (different basename) writes a new local file; old files are not
  deleted automatically, so prune deliberately.
- `sync prune` operates on **dest**, never on the object key.

## When something goes wrong

```text
addons/sourcemod/logs/bucket_sync.log
```

Look for `config error`, `chunk error`, `stall`, `VPK validation failed`, and
`sha256 mismatch`. The plugin never silently accepts a failed validation.

More: [README](README.md), [configuration](docs/CONFIGURATION.md),
[commands](docs/COMMANDS.md), [integrity](docs/DOWNLOAD-INTEGRITY.md).
