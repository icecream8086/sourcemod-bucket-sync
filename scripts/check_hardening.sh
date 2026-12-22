#!/usr/bin/env bash
# Verify that the optimized Linux extension carries the hardening we require.
# This checks linked evidence, not just that a flag appeared on the command line.
set -euo pipefail

so=${1:?usage: check_hardening.sh <extension.so>}
[[ -f "$so" ]] || { echo "missing extension: $so" >&2; exit 1; }

symbols=$(readelf -Ws "$so")

if ! grep -q '__stack_chk_fail' <<<"$symbols"; then
    echo "hardening: stack protector symbol missing (__stack_chk_fail)" >&2
    exit 1
fi

if ! grep -Eq '__[a-z0-9_]+_chk@GLIBC' <<<"$symbols"; then
    echo "hardening: FORTIFY_SOURCE wrappers missing (__*_chk)" >&2
    exit 1
fi

if ! readelf -l "$so" | grep -q 'GNU_RELRO'; then
    echo "hardening: GNU_RELRO program header missing" >&2
    exit 1
fi
if ! readelf -d "$so" | grep -q 'BIND_NOW'; then
    echo "hardening: BIND_NOW dynamic flag missing" >&2
    exit 1
fi

echo "-- Hardening OK: stack protector + FORTIFY + RELRO + BIND_NOW present"
