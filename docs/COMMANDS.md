# Commands

Server console command: `sync`.
Admin command: `sm_sync` (`ADMFLAG_CONFIG`).

Every sync command **re-reads both TOML files** before doing work. Long work is
queued to workers; commands return immediately.

## Reference

| Command | Behavior |
|---|---|
| `sync` | reread config; sync all entries if no players are connected |
| `sync force` | reread config; ignore the empty/player gate |
| `sync map <key|file[,..]>` | reread config; sync only matching entries |
| `sync cancel` / `sync stop` | request cancellation; partial files are kept |
| `sync clean [key]` | remove `.part`, `.part.bitmap`, `.part.sha256` for all/one entry |
| `sync prune [dest]` | remove target files by **dest** (all, or one matching dest/basename) |
| `sync status [key]` | overall + current-file progress bars and per-entry status |
| `sync watch status` | print full status every 2 seconds |
| `sync watch stop` / `off` | stop the watch |
| `sync reload` | reread config without starting a sync |
| `sync resetconf yes do as i say` | rewrite config templates with comments |
| `sync help` | print the command contract |

## Selectors

`sync map` accepts:

- full object key: `maps/foo.vpk`;
- local filename: `foo.vpk`;
- comma-separated list: `a.vpk,b.vpk`;
- spaces are preserved/rejoined by the plugin.

`sync status [key]` accepts the same key/filename matching for one entry.
`sync prune` matches **dest**, not key.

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
sync watch status
sync watch stop
```

The timer prints the same output as `sync status` every 2 seconds. It stops
automatically if the originating client disconnects or the plugin unloads.
