#!/bin/bash
# Build the deployable bucket-sync package (Debian 12 / 32-bit).
#
#   OPENDAL_LIB=/path/to/libopendal_c.so bash scripts/package.sh
#
# Output: dist/bucket-sync-debian12.tar.gz + SHA256SUMS
# Layout:
#   addons/sourcemod/extensions/bucket_sync.ext.2.l4d2.so
#   addons/sourcemod/extensions/libopendal_c.so
#   addons/sourcemod/plugins/bucket_sync.smx
#   addons/sourcemod/configs/{bucket_sync.toml,sync_map.toml}
set -euo pipefail

here=$(cd "$(dirname "$0")/.." && pwd)
dist="$here/dist"
mkdir -p "$dist"

image=${IMAGE:-bucket-build:local}
podman_cmd=${PODMAN_CMD:-podman}
sdk_volume=${SDK_VOLUME:-sm-sdk}
package_name=${PACKAGE_NAME:-bucket-sync-debian12.tar.gz}
config_src=${CONFIG_SRC:-"$here/configs/bucket_sync.toml"}
map_src=${MAP_SRC:-"$here/configs/sync_map.toml"}
readme_src=${README_SRC:-}
opendal_lib=${OPENDAL_LIB:-"$dist/libopendal_c.so"}
if [[ ! -f "$opendal_lib" ]]; then
    echo "== libopendal_c.so missing; building it"
    PODMAN_CMD="$podman_cmd" bash "$here/scripts/build-opendal-lib.sh" "$dist"
    opendal_lib="$dist/libopendal_c.so"
fi

work=$(mktemp -d "${TMPDIR:-/tmp}/bucket-package.XXXXXX")
trap 'rm -rf "$work" || true' EXIT
chmod 777 "$work"

stage="$work/stage"
mkdir -p "$stage/addons/sourcemod/extensions" \
         "$stage/addons/sourcemod/plugins" \
         "$stage/addons/sourcemod/configs"
: > "$stage/addons/sourcemod/extensions/bucket_sync.autoload"

bash "$here/scripts/check_native_abi.sh"

echo "== building 32-bit extension"
out="$work/build"
mkdir -p "$out"
chmod 777 "$out"
$podman_cmd run --rm --network none --user 0 \
    -v "$here:/work:ro" -v "$sdk_volume:/sdk:ro" -v "$out:/out" \
    -v anne-suite-ccache:/ccache -e CCACHE_DIR=/ccache \
    "$image" \
    bash -c '
        set -e
        cmake -S /work -B /out/cmake -G Ninja \
            -DCMAKE_BUILD_TYPE=Release \
            -DCMAKE_TOOLCHAIN_FILE=/work/cmake/toolchains/clang-strict.cmake \
            -DCMAKE_CXX_COMPILER_LAUNCHER=ccache \
            -DTEMPLATE_BUILD_EXTENSION=ON \
            -DTEMPLATE_ARCH=32 \
            -DTEMPLATE_CXX_STANDARD=20 \
            -DTEMPLATE_SM_API_MAX=8 \
            -DTEMPLATE_GLIBC_MAX=2.36 \
            -DTEMPLATE_ABI_UND_SYMBOL_PATTERN=bucket_sync \
            -DTEMPLATE_EXT_ASYNC_LOG=ON \
            -DSM_SDK_DIR=/sdk/sourcemod \
            -DHL2SDK_DIR=/sdk/hl2sdk >/out/cmake.log 2>&1
        cmake --build /out/cmake --target template_ext check_abi -j2 >/out/build.log 2>&1
        cp /out/cmake/bucket_sync.ext.2.l4d2.so /out/'
cp "$out/bucket_sync.ext.2.l4d2.so" "$stage/addons/sourcemod/extensions/"

echo "== compiling SourceMod plugin"
o="$work/plugin"
mkdir -p "$o"
chmod 777 "$o"
$podman_cmd run --rm --network none \
    -v "$here:/work:ro" -v "$sdk_volume:/sdk:ro" -v "$o:/out" \
    "$image" \
    bash -c 'cd /work && /sdk/scripting/spcomp64 -i/sdk/scripting/include \
        -o/out/bucket_sync.smx plugins/bucket_sync.sp >/out/spcomp.log 2>&1'
cp "$o/bucket_sync.smx" "$stage/addons/sourcemod/plugins/"

cp "$opendal_lib" "$stage/addons/sourcemod/extensions/libopendal_c.so"
cp "$config_src" "$stage/addons/sourcemod/configs/bucket_sync.toml"
cp "$map_src" "$stage/addons/sync_map.toml"

if [[ -n "$readme_src" ]]; then
    cp "$readme_src" "$stage/README.txt"
else
    cat > "$stage/README.txt" <<'EOF'
bucket-sync
===========

1. Copy addons/ to the game root (left4dead2/).
2. Edit addons/sourcemod/configs/bucket_sync.toml
   (root, storage endpoint/bucket/keys).
3. Edit addons/sync_map.toml (files to sync; default location).
4. Set BUCKET_ACCESS_KEY / BUCKET_SECRET_KEY or write values in the TOML.
5. Console: sync | sync force | sync cancel | sync help
   (sm_sync for admins with cfg flag).

libopendal_c.so must stay next to bucket_sync.ext.2.l4d2.so.
EOF
fi

tar czf "$dist/$package_name" -C "$stage" addons README.txt
(cd "$dist" && sha256sum "$package_name" > SHA256SUMS)
cat "$dist/SHA256SUMS"
echo "== done: $dist/$package_name"
