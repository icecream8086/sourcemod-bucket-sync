# Architecture round 3: enforceable ports and composition

Round 3 turns the Round 2 boundaries into build-checked contracts. It keeps
the existing download, resume, archive and maintenance behavior unchanged.

## Target graph

- `bucket_sync_contracts` is a dependency-free INTERFACE target exposing the
  public headers, `tl::expected`, the offset-width definition and C++20.
- Domain targets contain no concrete technology:
  `bucket_sync_async`, `bucket_sync_config`, `bucket_sync_crypto`,
  `bucket_sync_state`, `bucket_sync_util`, `bucket_sync_download`,
  `bucket_sync_maintenance`, `bucket_sync_http` and `bucket_sync_remote`.
- Concrete adapters are separate static targets:
  `bucket_sync_platform_libuv` (or the Win32 fail-closed stub),
  `bucket_sync_storage_opendal`, `bucket_sync_http_curl` and
  `bucket_sync_archive_libarchive`.
- `bucket_sync_runtime` is only an executable/test aggregate that links the
  selected domain modules and concrete adapters. Domain targets never link it.
- `bucket_sync_platform` and `bucket_sync_archive_port` are INTERFACE port
  targets; archive availability is a compile-time capability on the port, not
  a concrete libarchive link from the download module.

## Ownership and assembly

- `ExtensionRuntime` in `src/extension/composition_root.cpp` owns diagnostics,
  config store, services, progress, clock and worker pool. `extension.cpp`
  now only translates SourceMod callbacks/natives and renders status text.
- `SyncApplicationService`, `MaintenanceService`, `ChunkedDownloader`,
  `FileDownloader` and `ArchiveDownloader` receive an explicitly composed
  `OwnershipRepository`; production code no longer builds one from a callback.
- The test-only legacy maintenance helpers moved to
  `tests/maintenance_test_helpers.h`; they wrap the public two-phase
  maintenance API and are not compiled into the extension.

## Contracts

- `StorageBackend`, `ByteSource::OpenStream`, `CreateBackend`,
  `MakeCurlHttpTransport`, `JobBuilder::Build`, `FileDownloader::Run` and
  `ArchiveDownloader::Run`/`RunStaged` return `Result<T, Error>`.
- `TaskExecutor` is the narrow execution port implemented by `WorkerPool`;
  application services accept `TaskExecutor&`. `Clock`/`SystemClock` is the
  monotonic time port; `ProgressTracker` accepts an injected clock.
- `EventSink` is now the log/progress/maintenance output used by
  `RunController`, `SyncApplicationService` and `MaintenanceService`.
  Extension `DiagnosticsEventSink` adapts log events to the async log.
- `ProgressSnapshot` carries an immutable display key assigned when a job
  starts. Status no longer maps a dense job index through the mutable config
  vector; this fixes the `watch status`/`status` current-file mismatch.
- Strong keys no longer expose implicit string/path conversion operators;
  call sites use explicit `.Path()`, `.View()` or `.String()`.
- `ErrorKind` is now populated at the OpenDAL boundary from
  `opendal_error.code`, at HTTP range/status handling from the response
  status, and at the libcurl boundary from `CURLcode`. Retry classification
  checks `ErrorKind` first and only falls back to the legacy text vocabulary
  for `ErrorKind::Other`.
- `Clock` now covers `Now()` and cancellation-aware `SleepFor()`. The clock is
  injected into `ProgressTracker`, `JobBuilder`, `ArchiveDownloader`,
  `FileDownloader`, `ChunkedDownloader` and `SyncApplicationService`; retry
  deadlines, backoff sleeps, stall monitors and duration logs use that clock.
- Implementation-only headers moved out of `include/bucket_sync/`:
  `fsync`, `url_codec`, `vpk`, download sinks/publisher/resume store/retry and
  maintenance GC/fs-ops now live beside their `.cpp` files under `src/base/`.
  `unique_fd.h` was deleted; callers use `platform::FileHandle` directly.
- Concrete technology implementation headers for remote resolution moved from
  `include/bucket_sync/remote/` to private `src/remote/`; the public include
  tree no longer exposes nlohmann JSON. Extension-only player gate, progress
  bar, runtime paths and native argument headers moved under
  `include/extension/`.

## CI enforcement

`scripts/check_module_boundaries.py` now checks:

- protected targets do not link concrete adapter targets or the runtime
  aggregate; `bucket_sync_contracts` stays dependency-free;
- concrete technology includes are limited to their adapter translation units;
- public headers do not include concrete technology headers;
- base code does not include extension headers;
- composition-root-only calls cannot appear in `src/base`;
- existing raw-thread, direct-persistence and legacy-API rules remain.

The checker has a `--self-test` CTest target with synthetic positive and
negative cases, so a broken rule cannot silently pass.

## Validation

- 32-bit Linux host tests (archive + HTTP enabled, strict Clang): 28/28 pass.
- 32-bit ASan/UBSan host tests (archive + HTTP disabled): 27/27 pass.
- `clang-tidy` over library translation units: no diagnostics.
- 32-bit Linux extension bundle: GLIBC ceiling 2.36 OK, ABI OK.
- Architecture module-boundary checker and its self-test pass.
- Canonical CLI Z3 model: 50 checks pass; coverage matrix: 52 checks pass.

## Remaining follow-ups

1. The former private helpers `fsync`, `vpk` and `url_codec` now return
   `Result`; lower-level persistence/planning helpers (`StateStore::Load/Save`,
   archive manifest writers, resume/digest stores, publishers and maintenance
   plan functions) still use `bool + std::string&` internally and adapt at
   their callers. They already sit beside their implementations and can be
   migrated incrementally without reopening public headers.
2. Retry classification no longer needs message text for structured adapters;
   `ErrorKind::Other` retains the text fallback until the remaining legacy
   helpers above carry structured errors end to end.
3. Canonical CLI help/docs now use `sync start [--force] [-- <selector>]`,
   `sync status [--watch]`, `sync watch [stop]`, `sync cancel`,
   `sync clean [--] [selector]` and `sync prune [--] [dest]`. Legacy spellings
   remain accepted through the compatibility branch and can be removed in a
   major release after callers migrate.
