#!/bin/bash
# Build the local SourceMod extension image from containers/build/Containerfile.
#
# The image is a thin project layer over the published standard toolchain
# (Clang 23, CMake/Ninja, multilib, sanitizers, z3, qemu); this script only adds
# the archive/HTTP/SDK dependency layers.
#
# Downloads are multi-connection (aria2c) and kept in a host cache directory so
# a rebuild does not fetch them again:
#   apt/*.deb, opendal/*.tar.gz, cargo registry/git, cargo target.
#
#   bash scripts/build-image.sh
#
# BASE_IMAGE can override the standard image (for example a local test build).
set -euo pipefail

here=$(cd "$(dirname "$0")/.." && pwd)
podman_cmd=${PODMAN_CMD:-podman}
image=${IMAGE:-bucket-build:local}
base_image=${BASE_IMAGE:-ghcr.io/icecream8086/sourcemod-cpp-ext-template:alpha-0.0.1}
cache=${BUCKET_BUILD_CACHE:-${HOME}/.cache/bucket-sync-build}

mkdir -p \
    "$cache/apt" \
    "$cache/opendal" \
    "$cache/cargo-registry" \
    "$cache/cargo-git" \
    "$cache/cargo-target"

echo "== image:  $image"
echo "== base:   $base_image"
echo "== cache:  $cache"

mounts=(
    -v "$cache/apt:/var/cache/apt/archives:rw"
    -v "$cache/opendal:/root/.cache/opendal:rw"
    -v "$cache/cargo-registry:/usr/local/cargo/registry:rw"
    -v "$cache/cargo-git:/usr/local/cargo/git:rw"
    -v "$cache/cargo-target:/tmp/cargo-target:rw"
)

"$podman_cmd" build \
    --network host \
    --layers \
    "${mounts[@]}" \
    --build-arg "BASE_IMAGE=$base_image" \
    --build-arg KEEP_DEBS=1 \
    -t "$image" \
    -f "$here/containers/build/Containerfile" \
    "$here"

echo "== done: $image"
"$podman_cmd" image inspect "$image" --format '{{.Id}} {{.Size}}' 2>/dev/null || true
