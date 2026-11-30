#!/bin/bash
# Build the 32-bit OpenDAL C binding (libopendal_c.so) in a container.
#
#   bash scripts/build-opendal-lib.sh [output-dir]
#
# Requirements: podman (rootless is fine), network access for crates.io and
# the Rust i686 target. No host Rust/CMake installation is used.
set -euo pipefail

here=$(cd "$(dirname "$0")/.." && pwd)
podman_cmd=${PODMAN_CMD:-podman}
out=${1:-"$here/dist"}
mkdir -p "$out"

version="0.47.8"
url="https://dlcdn.apache.org/opendal/apache-opendal-bindings-c-${version}-src.tar.gz"
work=$(mktemp -d "${TMPDIR:-/tmp}/bucket-opendal.XXXXXX")
chmod 777 "$work"
trap 'rm -rf "$work" || true' EXIT

echo "== downloading OpenDAL C ${version}"
curl -fL --retry 3 -o "$work/src.tar.gz" "$url"
tar xzf "$work/src.tar.gz" -C "$work"
chmod -R a+rwX "$work"

echo "== building builder image"
$podman_cmd build --network host \
    -t localhost/opendal-c-builder:1.91-multilib \
    -f "$here/containers/opendal-c-builder.Containerfile" "$here"

echo "== building libopendal_c.so (i686)"
$podman_cmd run --rm --network host \
    -v "$work:/work" \
    -w /work \
    localhost/opendal-c-builder:1.91-multilib \
    bash -c '
        set -e
        export PATH=/usr/local/cargo/bin:$PATH
        rustup target add i686-unknown-linux-gnu >/dev/null
        cd "/work/apache-opendal-bindings-c-'"${version}"'-src/bindings/c"
        cargo build --release --target i686-unknown-linux-gnu \
            --features "opendal/services-s3,opendal/services-webdav"
        cp target/i686-unknown-linux-gnu/release/deps/libopendal_c.so /work/
    '

cp "$work/libopendal_c.so" "$out/libopendal_c.so"
file "$out/libopendal_c.so"
sha256sum "$out/libopendal_c.so"
echo "== done: $out/libopendal_c.so"
