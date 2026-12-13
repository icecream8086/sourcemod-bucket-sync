#!/bin/bash
# Parallel apt installer for the build image.
#
# `apt-get` downloads packages one at a time; behind WARP that is the slowest
# part of an image rebuild. This wrapper asks apt for the exact URIs, fetches
# them with aria2c using several connections per file, then lets apt install
# from /var/cache/apt/archives (bound to a persistent host cache by
# scripts/build-image.sh).
#
# Usage: apt-fast [install] [--no-install-recommends] <package>...
set -euo pipefail

if [ "$#" -eq 0 ]; then
    echo "usage: apt-fast [install] [apt-get options] <package>..." >&2
    exit 2
fi

args=("$@")
if [ "${args[0]}" = "install" ]; then
    args=("${args[@]:1}")
fi

if ! command -v aria2c >/dev/null 2>&1; then
    echo "apt-fast: aria2c is required" >&2
    exit 1
fi

uri_file=$(mktemp)
trap 'rm -f "$uri_file"' EXIT

# --print-uris resolves dependencies without downloading anything. The second
# field is the exact filename apt expects in /var/cache/apt/archives; it can
# differ from the URI basename (epoch versions get a "1%3a" prefix).
apt-get install --print-uris --yes --no-install-recommends "${args[@]}" \
    | awk -F"'" '
        NF >= 2 && $2 ~ /^https?:\/\// {
            name = $3;
            sub(/^[[:space:]]+/, "", name);
            split(name, fields, " ");
            print $2 "\t" fields[1] "\t" fields[2];
        }' \
    | while IFS=$'\t' read -r uri name size; do
        [ -n "$uri" ] || continue
        path="/var/cache/apt/archives/$name"
        # The host bind mount keeps completed archives between builds. Skip a
        # file only when its size matches apt's expectation.
        if [ -f "$path" ] && [ "$(stat -c%s "$path")" = "$size" ]; then
            continue
        fi
        printf '%s\n  out=%s\n' "$uri" "$name"
    done > "$uri_file"

if [ -s "$uri_file" ]; then
    count=$(wc -l < "$uri_file")
    echo "apt-fast: downloading $count package(s) with aria2c"
    # The bind-mounted cache is root-owned; apt's download sandbox runs as
    # _apt and must be able to read the completed archives.
    install -d -m 0755 /var/cache/apt/archives
    chmod 0755 /var/cache/apt/archives
    aria2c \
        --input-file="$uri_file" \
        --dir=/var/cache/apt/archives \
        --continue=true \
        --max-concurrent-downloads=8 \
        --split=16 \
        --max-connection-per-server=16 \
        --min-split-size=1M \
        --file-allocation=none \
        --auto-file-renaming=false \
        --allow-overwrite=true \
        --summary-interval=15 \
        --console-log-level=warn
    chmod 0644 /var/cache/apt/archives/*.deb 2>/dev/null || true
fi

# Prefer the already-downloaded archives. If one is missing or the cache is
# not readable, fall back to apt's normal downloader instead of failing.
if apt-get install --yes --no-install-recommends --no-download "${args[@]}"; then
    exit 0
fi

echo "apt-fast: cache incomplete, retrying with apt downloader"
apt-get install --yes --no-install-recommends "${args[@]}"
