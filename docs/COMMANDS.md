# Commands

Server console command: `sync`.
Admin command: `sm_sync` (`ADMFLAG_CONFIG`).

> 2026-12-07: the idle delay line, the forced run, archive extraction and
> remote source resolution (gamemaps / Steam Workshop) are implemented in
> `plugins/bucket_sync.sp` + `src/extension/extension.cpp`. `sync unzip` is still a
> planned contract.

Every command that starts work (`sync start`, `sync clean`, `sync prune`,
`sync reload`) re-reads both TOML files before doing work.
A start command validates the config synchronously; duplicate keys, duplicate
targets that are not both archives, or other TOML errors are reported directly
to the issuer via the last-error native instead of becoming a silent async
failure. `status`, `watch`, and `help` inspect the cached config; `resetconf`
uses the cached map path.

## Reference

| Command | Behavior |
|---|---|
| `sync start [--force] [--] [selector]` | reread config; wait out `[sync].idle_seconds` and the player gate, then sync all or selected entries. `--force` is server-console only, skips the delay/gate and runs the whole queue. Bare `sync` is the short form of `sync start`. |
| `sync cancel` | request cancellation; partial files are kept |
| `sync clean [--] [selector]` | remove `.part`, `.part.bitmap`, `.part.sha256`, `.part.durable` and extraction staging for all/one entry |
| `sync prune [--] [dest]` | remove target files (or archive-managed files) by **dest** (all, or one matching dest/basename) for enabled `sync = true` entries only; `sync = false` entries are skipped; never wipes shared addons/cfg |
| `sync unzip <dest\|key>` | **planned/manual**: extract a downloaded gamemaps zip; never automatic |
| `sync status [--watch] [--] [selector]` | overall line + separate current-file line + per-entry table; `--watch` starts polling |
| `sync watch` / `sync watch stop` | start/stop the 2-second status poll |
| `sync reload` | reread config without starting a sync |
| `sync resetconf yes do as i say` | rewrite config templates with comments |
| `sync help` | print the command contract |

## Delay line and forced run

- "Player" means a real client. Bots, SourceTV and Replay do not count and do
  not touch the idle clock.
- The idle clock starts when the last real player disconnects. `sync` never
  starts inside the `[sync].idle_seconds` window: it arms a delayed start
  instead. A real player joining during the wait aborts the pending start
  (no Stat, no Range, no downloads); a human must run `sync` again later.
- A real player joining during a normal run is the emergency brake: cancel,
  keep `.part`/bitmaps, and resume on the next `sync` once the delay line has
  elapsed again.
- `sync start -- <selector>` obeys the same player gate and delay line as
  `sync`; only the entry selection differs.
- `sync start --force` is server-console-only. It starts immediately, ignores
  the delay line and the player gate, and is exempt from
  the emergency brake. Once entered it keeps running the queue: a player
  joining or leaving never aborts it; only an explicit `sync cancel` or an
  unrecoverable error stops it.
- Entries are still committed one by one: each final file is replaced only
  after that entry's own download and verification, and a later failure does
  not roll back entries already committed.
- Retryable chunk errors keep retrying with capped backoff until success or an
  explicit cancel; the per-run retry budget does not abort a forced run.
- `sync start --force` never overlaps another run: while `Running`, `Cancelling` or
  `Maintenance`, it returns `busy` instead of queueing.

## Remote sources

`url` entries (gamemaps details pages and Steam Workshop items/collections) are
resolved and downloaded by the extension: Steam through the public Web API
(`GetCollectionDetails` + `GetPublishedFileDetails`), gamemaps through its
detail page (optional best-effort login when configured). A Steam collection
expands to one entry per child and requires a directory `dest`; a single item
may target a file or directory. The plugin only passes entry selectors;
credentials and SigV4 stay in `bucket_sync.toml` / environment and are never
read, printed or cached by the plugin. Resolution is best effort and may fail.

`sync clean` also removes remote `.part` sidecars and extraction staging;
`sync prune` removes remote files recorded in the state manifest without
deleting unrelated files in a shared directory.
`sync prune` skips entries with `sync = false`, regardless of whether a dest
filter is supplied. `sync clean` remains responsible for their partial
sidecars and staging.

`sync unzip` is a planned manual command; it is not implemented yet.

## Selectors

`sync start --` and the selector-taking actions accept:

- full object key: `maps/foo.vpk`;
- local filename: `foo.vpk`;
- comma-separated list: `a.vpk,b.vpk`;
- spaces are preserved/rejoined by the plugin.

`sync -- <selector>` is the short form of `sync start -- <selector>`.
`--` terminates option parsing so selectors beginning with `-` or containing
spaces are passed literally.
`sync status -- <selector>` accepts the same key/filename matching for one
entry. `sync prune -- <dest>` matches **dest**, not key.

Compatibility aliases from the earlier grammar (`force`, `map`, `stop`,
`cleanup`, `?`, `watch status`, `watch off`, and the `status stop`/`status off`
spellings) are normalized internally but are not part of the canonical help.

## Destructive reset

Only the exact phrase works:

```text
sync resetconf yes do as i say
```

Incomplete input is refused without touching files. The command rewrites:

- `addons/sourcemod/configs/bucket_sync.toml`;
- the configured `sync_map.toml` (or the default path).

Templates include their comments. There is no automatic backup.

## Watch

```text
sync status --watch
sync watch stop
```

The timer prints the overall line and, when a file is active, a separate
current-file line every 2 seconds (not the full entry table). `sync watch`
starts the same poll. It stops
automatically when the sync reaches `completed`/`failed`, when there is no
pending/running work and the state returns to idle, if the originating client
disconnects, or when the plugin unloads. On failure the stop line includes the
last error (`BucketSync_LastError`), so a late-file failure is not reported as
a bare "failed". Use `sync status` for the full per-entry table.

## Contract check

`python3 verify/verify_sync_cli.py` runs the Z3 model of this table against the
`HandleSync` branch order. `python3 verify/verify_sync_cli_matrix.py` checks the
RunState/player/worker gate, reply mapping, and sub-branch reachability.
See [SYNC-CLI-FORMAL.md](SYNC-CLI-FORMAL.md).
