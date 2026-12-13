# Target group transaction

Status: implemented for archive jobs. A target may receive several archive
keys; each key keeps its own manifest, and the group is published once.

## Plan

`JobBuilder` treats the source key as the identity:

- enabled object keys must be unique;
- a remote part is deduplicated by `(target, state_key)`;
- repeated archive targets are allowed and become one group;
- a file target (or an archive/file mix) still requires a unique target;
- archive files that two keys both claim are rejected by the publisher before
  the target is replaced.

## Stage

For a group with `N > 1` archive jobs:

```text
<target>.group.tmp/<index>/     # per-key extraction staging
```

Each archive is downloaded/extracted independently with the normal direct,
ranged or after-mode path. A single archive keeps the historical staging path
so after-mode resume and sidecars stay compatible.

## Publish

`PublishMergedTree(target, overlays)`:

1. copies the existing target (unmanaged files survive);
2. overlays every staged archive in deterministic member order;
3. rejects the same relative file owned by two archives;
4. `FsyncTree` over files and directories;
5. one `rename` (new target) or `RENAME_EXCHANGE` (existing target);
6. `FsyncDirectory(target)`;
7. only then writes one state entry per key and saves the manifest once.

A crash before the rename/exchange leaves the old target; a crash after it
leaves the complete new group. A crash between publish and state save makes the
next run re-stage/re-publish, which is idempotent.

## State schema

Version 2:

```json
"archives": {
  "addons/shared": {
    "packs/a.tar.zst": { "key": "...", "size": 1, "identity": "...", "managed_files": true, "files": {} },
    "packs/b.tar.zst": { ... }
  }
}
```

Version 1 (`target -> one entry`) is still loaded and is migrated on the next
save. `FindArchive(target, key)` is the idempotency lookup; `FindArchives(target)`
is used by prune.

## Skip / prune

- `ArchiveTreeCurrent` checks the per-key record and re-hashes every file in
  that key's manifest before skipping.
- Re-running the same group is a no-op (`range_calls == 0` in tests).
- Prune removes only files owned by the entry's key; a remote collection
  archive removes all part keys recorded under its target. Unmanaged files in a
  shared target are never touched.

## Failure rules

- Stage failure: remove group staging, old target unchanged.
- Ownership conflict: remove group staging, old target unchanged, no state.
- Publish/fsync failure before visibility: old target unchanged.
- State save failure after publish: target is complete, state lags; next run
  re-downloads/re-publishes safely.
