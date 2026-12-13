# Platform support

| Component | Linux | Windows |
|---|---|---|
| SourcePawn plugin `bucket_sync.smx` | ✅ | ✅ (same `.smx`) |
| Extension `bucket_sync.ext.2.l4d2.so` | ✅ 32-bit i386 | ❌ not yet |
| Host tests | ✅ | ⚠️ downloader/backend tests are POSIX-only |
| Release package | ✅ | plugin/configs only |

## Why Windows extension is not shipped yet

The extension currently depends on POSIX-specific code:

- `open/pread/pwrite/ftruncate/fsync` in `src/base/download/downloader.cpp`;
- `dlopen/dlsym` for the OpenDAL C library in `src/base/storage/backend.cpp`;
- Linux `tier0_srv`/`vstdlib_srv` link names and `-m32`/`-fPIC` flags.

A Windows `.dll` needs:

1. `CreateFileW`/`ReadFile`/`WriteFile` (overlapped offsets) or `_lseeki64` +
   `_write` wrappers;
2. `LoadLibraryA`/`GetProcAddress`/`FreeLibrary` for `opendal_c.dll`;
3. MSVC 32-bit build with SourceMod/HL2SDK Windows import libraries;
4. an `opendal_c.dll` built for `i686-pc-windows-msvc`.

The plugin is platform-independent and is built for both Linux and Windows in
CI. Windows extension support is a separate port, not a packaging toggle.
