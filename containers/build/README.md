# Linux build image

Thin project layer over the shared SourceMod C++ toolchain image:

```text
ghcr.io/icecream8086/sourcemod-cpp-ext-template:alpha-0.0.1
  + SourceMod + HL2SDK
  + static libarchive + zstd + zlib
  + static libcurl + OpenSSL
  + 32-bit OpenDAL
```

The base supplies Debian 12 (GLIBC 2.36), Clang 23 strict, CMake, Ninja,
multilib, sanitizer runtimes, z3 and qemu. This layer adds:

- SourceMod + HL2SDK pinned by commit;
- 32-bit `libopendal_c.so` built from OpenDAL C 0.47.8;
- static 32-bit archive stack under `/opt/archive-deps`: libarchive 3.8.11,
  zstd 1.5.7, zlib 1.3.1 (tar/zstd/gzip/zip; see
  [docs/ARCHIVE-STACK.md](../../docs/ARCHIVE-STACK.md));
- static 32-bit libcurl/OpenSSL under `/opt/http-deps`.

## Rebuild locally

Use the wrapper; it keeps downloads in a host cache and fetches with multiple
connections:

```bash
bash scripts/build-image.sh
```

Options:

| Variable | Default | Purpose |
|---|---|---|
| `IMAGE` | `bucket-build:local` | output tag |
| `BASE_IMAGE` | `ghcr.io/icecream8086/sourcemod-cpp-ext-template:alpha-0.0.1` | standard toolchain base |
| `BUCKET_BUILD_CACHE` | `~/.cache/bucket-sync-build` | apt/cargo/OpenDAL cache |

CN example:

```bash
bash scripts/build-image.sh
```

The cache stores apt archives, the OpenDAL tarball, cargo's registry and target
directory, so changing the extension source only recompiles the extension.

## CI / manual image build

```bash
podman build -f containers/build/Containerfile -t bucket-build .
podman run --rm -v "$PWD:/work" -v "$PWD/linux-bundle:/out" bucket-build \
  bash -c 'SM_SDK_DIR=/opt/sdk/sourcemod \
           HL2SDK_DIR=/opt/sdk/hl2sdk \
           OPENDAL_LIB=/opt/opendal/libopendal_c.so \
           bash scripts/build-linux-bundle.sh /out'
```

The image is published by `.github/workflows/build-image.yml` to:

```text
ghcr.io/icecream8086/sourcemod-bucket-sync-build:<content-hash>
```

The tag is derived from `Containerfile` + `scripts/clang-strict.sh`, so an
existing image is reused until the build inputs change.
