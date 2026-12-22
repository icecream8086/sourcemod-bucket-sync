#!/bin/bash
# Build the Linux 32-bit extension bundle in the current environment.
#
#   SM_SDK_DIR=/path/to/sourcemod \
#   HL2SDK_DIR=/path/to/hl2sdk \
#   OPENDAL_LIB=/path/to/libopendal_c.so \
#   bash scripts/build-linux-bundle.sh [output-dir]
#
# Output:
#   <out>/addons/sourcemod/extensions/bucket_sync.ext.2.l4d2.so
#   <out>/addons/sourcemod/extensions/bucket_sync.autoload
#   <out>/addons/sourcemod/extensions/libopendal_c.so
set -euo pipefail

here=$(cd "$(dirname "$0")/.." && pwd)
out=${1:-"$here/dist/linux-bundle"}
: "${SM_SDK_DIR:?set SM_SDK_DIR to the SourceMod source tree}"
: "${HL2SDK_DIR:?set HL2SDK_DIR to the hl2sdk-l4d2 source tree}"
: "${OPENDAL_LIB:?set OPENDAL_LIB to a 32-bit libopendal_c.so}"

[[ -f "$OPENDAL_LIB" ]] || { echo "missing OPENDAL_LIB: $OPENDAL_LIB" >&2; exit 1; }

build=$(mktemp -d "${TMPDIR:-/tmp}/bucket-linux-bundle.XXXXXX")
trap 'rm -rf "$build" || true' EXIT

cmake -S "$here" -B "$build/cmake" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_TOOLCHAIN_FILE="$here/cmake/toolchains/clang-strict.cmake" \
    -DTEMPLATE_BUILD_EXTENSION=ON \
    -DTEMPLATE_BUILD_TESTS=OFF \
    -DTEMPLATE_ARCH=32 \
    -DTEMPLATE_CXX_STANDARD=20 \
    -DTEMPLATE_SM_API_MAX=8 \
    -DTEMPLATE_GLIBC_MAX=2.36 \
    -DTEMPLATE_ABI_UND_SYMBOL_PATTERN=bucket_sync \
    -DTEMPLATE_EXT_ASYNC_LOG=ON \
    -DBUCKET_ARCHIVE_ROOT="${BUCKET_ARCHIVE_ROOT:-/opt/archive-deps}" \
    -DSM_SDK_DIR="$SM_SDK_DIR" \
    -DHL2SDK_DIR="$HL2SDK_DIR"
cmake --build "$build/cmake" --target template_ext check_glibc check_abi -j2
bash "$here/scripts/check_hardening.sh" \
    "$build/cmake/bucket_sync.ext.2.l4d2.so"

mkdir -p "$out/addons/sourcemod/extensions"
cp "$build/cmake/bucket_sync.ext.2.l4d2.so" "$out/addons/sourcemod/extensions/"
cp "$OPENDAL_LIB" "$out/addons/sourcemod/extensions/libopendal_c.so"
: > "$out/addons/sourcemod/extensions/bucket_sync.autoload"
echo "== Linux extension bundle: $out"
find "$out" -maxdepth 4 -type f -printf '%s %p\n'
