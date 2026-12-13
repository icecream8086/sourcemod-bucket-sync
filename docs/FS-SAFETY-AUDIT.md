# Filesystem safety audit (2026-12-11)

Scope: every destructive filesystem operation under `src/`, `plugins/`,
`scripts/`, `publisher/scripts/` and `tools/`. Triggered by the archive-prune
bug that removed a shared `left4dead2/addons/` destination.

## Rules

1. A destructive operation must target either:
   - a file/dir explicitly named by a validated `sync_map.toml` dest, or
   - a temp/staging path derived from that target, or
   - a file recorded in a managed state manifest.
2. Never call `remove_all()` on a **shared** addons/cfg destination.
3. Manifest records for shared archive targets must be generated from the
   extraction staging tree, not from the post-merge target tree.
4. Older manifests without `managed_files` are not ownership proof.
5. Paths from state/config are checked with lexical containment before removal.

## Findings and guards

| location | operation | guard | coverage |
|---|---|---|---|
| `downloader.cpp: RemoveExtractionStaging` | `remove_all(staging)` | `staging = target.parent/(name + ".extract.tmp")`; empty staging ignored; `remove_all` does not follow a symlink staging | `CleanOnlyRemovesStagingAndMerge`, `CleanDoesNotFollowStagingSymlink` |
| `downloader.cpp: PublishExtracted` | `remove_all(merge)`, `remove_all(staging)` | merge/staging are sibling temp names derived from the validated target; only those exact paths | archive tests (staging/merge/atomic publish) |
| `downloader.cpp: PruneDownloadedFiles` archive | `remove_all(target)` | only for a dedicated target (`extract_into_subdir=true` or `target.filename()==archive-stem`); never a shared `addons/`/`cfg/` | `SubdirModePrunesOnlyItsOwnDirectory` |
| `downloader.cpp: PruneDownloadedFiles` managed archive | per-file `remove()` | only manifest files recorded from staging; each path re-checked under target; unmanaged records refused | `ManagedManifestPreservesSharedDestination`, `ManagedManifestRejectsPathTraversal`, `UnmanagedManifestRefusesSharedDestination` |
| `downloader.cpp: PruneDownloadedFiles` file | `remove(target)` | target is a validated dest path | `FilePruneRemovesOnlyTheConfiguredFile` |
| `downloader.cpp: PruneDownloadedFiles` remote collection | per-file `remove()` | only state entries whose key is a remote URL and whose path is under target | `RemotePruneRemovesOnlyRecordedParts` |
| `downloader.cpp: RemoveEmptyDirs` | `remove(dir)` | only empty directories below target | managed shared-destination test |
| `downloader.cpp: DownloadFile` | sidecar `remove()`; `rename(part,target)` | sidecars derive from target; target validated | downloader tests |
| `state_store.cpp: Save` | `rename(temp,path)` | temp is `path + ".tmp"`; no recursive delete | state tests |
| `extension.cpp: ResetConf` | writes config/map templates | does not touch addons/cfg contents | config tests / manual |
| `scripts/*.sh` | `rm -rf "$work"` traps | all from `mktemp -d`; quoted | shell review |
| `publisher/scripts/*.py` | `shutil.rmtree(tmp/work)` | all from `tempfile.mkdtemp` | Python script review |
| `plugins/bucket_sync.sp` | `sync clean`/`sync prune` dispatch | no `clear` command; clean=sidecars/staging, prune=target | command help/tests |

## GoogleTest

`tests/test_fs_safety_gtest.cpp` (GoogleTest 1.12.1, vendored under
`third_party/googletest`) covers:

- managed archive manifest preserves unrelated files in a shared dest;
- unmanaged legacy manifest refuses to delete a shared archive target;
- archive manifest path traversal is refused;
- clean removes only staging/merge, keeps published files;
- clean never follows a staging symlink;
- file prune removes only the configured file;
- remote prune removes only recorded parts and keeps unrelated files;
- `extract_into_subdir` prune removes only its own directory.

Run:

```bash
cmake -S . -B build -DTEMPLATE_BUILD_EXTENSION=OFF \
  -DTEMPLATE_ARCH=32 -DTEMPLATE_CXX_STANDARD=20 \
  -DBUCKET_ENABLE_ARCHIVE=ON -DBUCKET_ENABLE_HTTP=ON
cmake --build build -j --target bucket_sync_fs_safety_gtest
ctest --test-dir build -R bucket_sync_fs_safety --output-on-failure
```

Full 32-bit ctest: 18/18.

## Residual risks

- A user who names a shared directory as a **dedicated** archive dest with
  `extract_into_subdir=true` can still get that directory removed by prune;
  that is explicit configuration, not implicit ownership.
- Third-party Python scripts and external plugin content are outside the C++
  ownership model; they are not restored by this repository.
- Symlink/hardlink attacks inside an archive are rejected by the extractor;
  the filesystem tests cover staging symlink handling, not every platform's
  `remove_all` implementation.
