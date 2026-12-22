# Building

## Host tests (no SDK)

Default configure uses the L4D2 strict profile: `clang++-strict` + C++20,
`-Werror`. If the wrapper is absent, CMake emits a warning and falls back to the
host compiler; strict lifetime/ABI/GLIBC checks are then **not** active.

Sanitizer builds automatically force shared libstdc++:
static libstdc++ + ASan can hang in the loader. With the default clang wrapper,
install its ASan runtime (`libclang_rt.asan*`) or configure sanitizers with GCC
(`-DCMAKE_CXX_COMPILER=/usr/bin/g++ -DCMAKE_C_COMPILER=/usr/bin/gcc`).
Sanitizers compile with `-fno-sanitize-recover=all`; a UBSan diagnostic therefore
fails the test instead of allowing a green exit. On 32-bit clang builds pass
`-DCMAKE_EXE_LINKER_FLAGS=-lgcc` for the static 32-bit libuv archive.

Host code coverage uses GCC gcov (the project image has GCC 12/gcov, not
llvm-cov): configure with `-DCMAKE_CXX_COMPILER=g++ -DTEMPLATE_COVERAGE=ON`
and run `scripts/coverage-report.sh <build-dir> <report-dir>`.

Experimental CFI is opt-in with `-DTEMPLATE_ENABLE_CFI=ON` (Clang + LTO); the
extension must still be validated in real srcds before production use.

Optimized Linux clang/GCC Release builds define `_FORTIFY_SOURCE=3` (Debug and
sanitizer builds stay unfortified). The extension bundle build checks that the
linked artifact contains the stack-protector fail symbol and `__*_chk` FORTIFY
wrappers. The 64-bit TSan job needs `setarch x86_64 -R` and an unconfined
seccomp profile in a rootless container to make the shadow-memory layout usable.
TSan is unsupported on i386, so it is a 64-bit core-thread job with archive and
HTTP disabled; see [SECURITY-GATES.md](SECURITY-GATES.md) for the coverage limits.

Bounds safety is enforced with `-Wunsafe-buffer-usage` for project sources and
tests (download/archive/http/state, VPK, SHA, distance). Vendored third-party
code remains exempt.

Performance note: the distance ISA tests and the 32-bit benchmark still run;
AVX2 on i386 is sensitive to host frequency/benchmark noise, so use repeated
runs before drawing throughput conclusions.

## Toolchain image

The build image is a thin layer over the published SourceMod C++ toolchain:

```text
ghcr.io/icecream8086/sourcemod-cpp-ext-template:alpha-0.0.1
  -> bucket-build
       + SourceMod/HL2SDK
       + static libarchive/zstd/zlib
       + static libcurl/OpenSSL
       + 32-bit OpenDAL
```

LLVM/Clang 23, CMake, Ninja, ccache, 32-bit multilib, sanitizer runtimes, z3
and qemu come from the base; this repository does not reinstall them. The local
image only adds the dependency/SDK layers.

```bash
bash scripts/build-image.sh
# optional: BASE_IMAGE=... for a local toolchain test
```

Release packaging uses Clang 23 from the standard image. Clang 22 is retired
for this project; host builds still need `clang++-strict`.

```bash
cmake -S . -B build -G Ninja -DTEMPLATE_BUILD_EXTENSION=OFF
cmake --build build
ctest --test-dir build --output-on-failure
```

Explicit toolchain selection still works and is required to pin a different
compiler:

```bash
cmake -S . -B build -G Ninja \
  -DTEMPLATE_BUILD_EXTENSION=OFF \
  -DCMAKE_TOOLCHAIN_FILE=cmake/toolchains/clang-strict.cmake
```

## Extension (Linux 32-bit)

Requirements:

- CMake ≥ 3.16, Ninja, C++20 clang;
- 32-bit multilib;
- SourceMod 1.12 headers (`SM_SDK_DIR`);
- HL2SDK-L4D2 (`HL2SDK_DIR`);
- static 32-bit libarchive/zstd/zlib under `BUCKET_ARCHIVE_ROOT`
  (`/opt/archive-deps` in the build image; see
  [ARCHIVE-STACK.md](ARCHIVE-STACK.md));
- `libopendal_c.so` built for 32-bit Linux (see
  `scripts/build-opendal-lib.sh`).

```bash
cmake -S . -B build32 -G Ninja \
  -DTEMPLATE_BUILD_EXTENSION=ON \
  -DTEMPLATE_ARCH=32 \
  -DTEMPLATE_CXX_STANDARD=20 \
  -DTEMPLATE_SM_API_MAX=8 \
  -DTEMPLATE_GLIBC_MAX=2.36 \
  -DSM_SDK_DIR=/path/to/sourcemod \
  -DHL2SDK_DIR=/path/to/hl2sdk-l4d2
cmake --build build32 --target template_ext check_package
```

Output:

```text
bucket_sync.ext.2.l4d2.so
bucket_sync.autoload
```

## Release package (Debian 12 / GLIBC 2.36)

```bash
PODMAN_CMD="podman" bash scripts/package.sh
```

The script builds the extension in the Debian 12 image, compiles
`plugins/bucket_sync.sp` with SourceMod's `spcomp64`, adds
`libopendal_c.so` and the config templates, then writes:

```text
dist/bucket-sync-debian12.tar.gz
dist/SHA256SUMS
```

`*.smx` is intentionally **not** tracked in git; it is produced by the package
script/CI from `plugins/bucket_sync.sp`.

## Rebuild the build image

`scripts/build-image.sh` rebuilds `containers/build/Containerfile` with a
persistent host cache:

```bash
bash scripts/build-image.sh
```

The wrapper keeps apt archives, the OpenDAL tarball, cargo registry and cargo
target under `~/.cache/bucket-sync-build`; the Containerfile additionally keeps
the pinned archive/curl tarballs in a BuildKit cache mount
(`/download-cache`). The image fetches SourceMod/HL2SDK from the pinned GitHub
commits exactly like CI; there is no prepared-SDK shortcut.

## CI

- `.github/workflows/ci.yml`:
  - workflow lint via actionlint;
  - Linux host tests;
  - plugin compile on Linux and Windows using SourceMod 1.12;
  - plugin/config packages for both platforms.
- `.github/workflows/release.yml`:
  - manual (`workflow_dispatch`) plugin release build.

The Linux extension is not built in the default public CI because it needs the
SourceMod/HL2SDK trees and a 32-bit OpenDAL build; use `scripts/package.sh` or
the release pipeline with those dependencies available.

## Windows

The plugin is platform-independent. A Windows extension `.dll` needs the port
described in [PLATFORM.md](PLATFORM.md).


## Automatic version release

`.github/workflows/version-release.yml` runs on pushes to `master`/`main`
that touch `plugins/bucket_sync.sp`:

1. extracts `version = "..."` from the plugin;
2. compares it with the previous commit;
3. if it changed and no `v<version>` tag exists, builds the plugin on Linux and
   Windows and creates a GitHub release tagged `v<version>`.

The extension itself is built separately with the LLVM/clang release image;
the workflow releases the cross-platform plugin/config package. Manual tag
releases remain available through the `Release` workflow dispatch.
