# Platform support

| Component | Linux | Windows |
|---|---|---|
| SourcePawn plugin `bucket_sync.smx` | ✅ | ✅ (same `.smx`) |
| Extension `bucket_sync.ext.2.l4d2.so` | ✅ 32-bit i386 | ❌ not yet |
| Host tests | ✅ | ⚠️ Windows scaffold only; stubs fail closed |
| Release package | ✅ | plugin/configs only |

## Current Windows status

OS-specific code is now behind platform ports:

- FileIo (`platform/file_io.h`): libuv on Linux; Windows stub fails closed.
- DynamicLibrary (`platform/dynamic_library.h`): libuv/dlfcn on Linux;
  Windows stub fails closed.
- MemoryStats (`platform/memory_stats.h`): Linux `/proc` + libuv fallback;
  Windows stub returns unavailable.
- `SyncDirectory` and `ExchangeDirectories` on Windows must remain fail-closed
  until a Windows-specific crash-consistency protocol is implemented and
  checked against the formal model.

See [WINDOWS-PORT.md](WINDOWS-PORT.md) for the dependency list (SourceMod /
HL2SDK, `opendal_c.dll`, static OpenSSL/curl/archive) and the durability
boundary. Windows extension support is a separate port, not a packaging
toggle.

The plugin is platform-independent; the extension is currently shipped only
for Linux.
