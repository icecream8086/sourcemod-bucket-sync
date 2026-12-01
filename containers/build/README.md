# Linux build image

Self-contained environment for the 32-bit Linux extension:

- Debian 12 (GLIBC 2.36 baseline);
- Clang 21 / LLVM from apt.llvm.org;
- CMake, Ninja, multilib, `file`, `zip`;
- SourceMod + HL2SDK pinned by commit;
- 32-bit `libopendal_c.so` built from OpenDAL C 0.47.8.

Build locally:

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
