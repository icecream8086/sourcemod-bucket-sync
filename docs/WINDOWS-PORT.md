# Windows port scaffold

Windows extension support is not implemented yet. This repository only keeps a
compile-time scaffold so the platform boundary stays explicit:

- `WIN32` selects `src/platform/win32/stub.cpp` instead of the libuv adapter.
- FileIo, DynamicLibrary and MemoryStats stubs fail closed with
  `ErrorKind::Internal`; `ReadMemoryStats` returns `nullopt`.
- Configuring with `TEMPLATE_BUILD_EXTENSION=ON` on Windows is rejected with a
  message pointing here. Host tests can be configured with
  `-DTEMPLATE_BUILD_EXTENSION=OFF`.

## Crash-consistency boundary

libuv is only an OS primitive adapter. POSIX's directory `fsync` ordering is
not equivalent to Windows `FlushFileBuffers` / rename semantics. In
particular, Windows has no portable directory fsync. The Windows FileIo
implementation must therefore define a separate durability protocol and be
checked against the crash model before `SyncDirectory` or
`ExchangeDirectories` can succeed. Until then these operations must fail
closed; the current libuv Windows branch follows the same rule.

## Dependencies needed for a real Windows extension

1. **SourceMod / HL2SDK**: 32-bit Windows SDK import libraries
   (`tier0_srv`, `vstdlib_srv`, SourceMod extension API) and a Windows
   `smsdk_ext` build profile.
2. **OpenDAL**: `opendal_c.dll` built for `i686-pc-windows-msvc` with its C
   headers; DynamicLibrary must map `LoadLibraryA`/`GetProcAddress`/`FreeLibrary`
   and resolve a module-relative path (or document an install path).
3. **libcurl / OpenSSL**: 32-bit static or import libraries matching the
   selected compiler/runtime, plus the OpenSSL EVP header configuration.
4. **libarchive / zstd / zlib**: 32-bit Windows static libraries for the
   archive stack, or a Windows archive adapter.
5. **FileIo durability**: a Windows-specific implementation using
   `CreateFileW`/`ReadFile`/`WriteFile`/`FlushFileBuffers` and an explicitly
   specified atomic replace/move protocol; no POSIX directory fsync assumption.
6. **Packaging**: a `.dll` with the Windows ABI, runtime DLL dependencies and
   a corresponding SourceMod extension filename.

The SourcePawn plugin and configuration remain platform-independent; Windows
extension support is a separate port, not a CMake toggle.
