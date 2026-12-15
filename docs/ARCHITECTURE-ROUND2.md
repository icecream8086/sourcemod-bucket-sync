# Second architecture review (round 2)

This is the post-refactor baseline after the platform ports, ownership/DI
work, strong key types, include-root split, event adapters and Windows
scaffold. The scan is intentionally conservative: remaining debt is listed
rather than hidden behind an allowlist.

## Verified boundaries

### Platform adapters

Business modules no longer call POSIX raw file APIs or `dlopen` directly:

- `FileIo` owns open/read/write/truncate/fsync/size and directory exchange.
- `DynamicLibrary` owns `dlopen`/`dlsym` and shared-module path lookup.
- `MemoryStats` owns `/proc/self/status` and resident-set fallback.
- `platform/libuv` is the Linux implementation; `platform/win32/stub.cpp` is
  fail-closed for the Windows scaffold.

The only remaining base-module raw threads are the allowlisted bounded worker
threads in `async.cpp`, `archive.cpp`, `file_downloader.cpp` and the remote
test. They are hidden behind `WorkerPool`/job ownership or are deliberately
bounded download workers.

### Dependency direction

- Extension-only headers live under `include/extension/bucket_sync/`.
- Base targets expose only `include/`; extension targets and the three
  extension-focused tests explicitly add `include/extension`.
- `SyncDependencies` supplies backend, HTTP, resolver and OwnershipRepository
  factories from `src/extension/composition_root.cpp`.
- Download/maintenance production paths receive the ownership object/factory;
  leaf fallbacks remain only for compatibility with isolated unit tests.

### Strong keys

`include/bucket_sync/strong_keys.h` defines:

- `TargetPath`
- `StateKey`
- `ArchiveKey`
- `TargetGeneration`

They are applied at the cross-module boundaries in `TargetPolicy`,
`StateStore`, archive manifests and manifest removal. Internal JSON/string
conversion stays explicit/contained.

### Event and quality gates

- `EventSink`, `RunObserver` and log/progress/maintenance event payloads are
  defined in `event_sink.h`; adapters connect `LogFn`, `ProgressTracker`,
  `MaintenanceReport` and `Diagnostics`.
- clang-tidy runs on every translation unit in the configured compile
  database, not a shell glob that can include disabled archive sources.
- CMake now enforces extension/base include-root separation; the Python
  boundary script only carries rules CMake cannot express.

## Remaining debt / next round

1. **Event wiring**: `RunController` and `StatusQueryService` still use direct
   `Diagnostics`/`ProgressTracker` calls. The `EventSink` and `RunObserver`
   adapters are ports, not yet wired through every run lifecycle transition.
2. **Ownership fallbacks**: `FileDownloader`, `ArchiveDownloader` and the
   legacy maintenance report helpers still construct a repository for test
   compatibility when no injected context is present. Production composition
   passes ownership, but the fallback should eventually be removed or moved to
   an explicit test factory.
3. **Strong types at serialization edges**: underlying JSON fields and many
   private helpers still store `std::string`; adding implicit conversion
   operators kept the first batch incremental. The next pass can tighten
   accessors and remove compatibility conversions where tests allow.
4. **Windows durability**: the Windows port is a fail-closed scaffold only.
   `SyncDirectory` / `ExchangeDirectories` and the OpenDAL DLL loader need a
   Windows-specific crash-consistency design before they may succeed.
5. **Raw threads**: the Python allowlist remains for `std::thread`/`std::jthread`
   in the bounded async/archive/downloader paths. The next semantic check can
   replace this with a clang-query/clang-tidy rule if those tools are added to
   the build image.
6. **Benchmark artifact**: the one-off SHA256 benchmark was removed after
   choosing OpenSSL EVP. If performance becomes a release gate again, add a
   persistent benchmark target rather than a temporary source file.
7. **Local formal material**: `verify/deletion/` and `verify/smt-gherkin/`
   remain untracked local artifacts and must never be pushed.

## Validation baseline

At the end of round 2:

```text
host tests                 26/26
clang-tidy                 39 compiled units, no warning/error
module boundary script     passed
extension bundle           Clang 23, 32-bit, GLIBC max 2.36, ABI OK
Windows scaffold           WIN32 platform stub configure/build + syntax OK
```

No production writes or pushes were performed as part of the refactor.
