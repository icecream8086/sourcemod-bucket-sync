#!/bin/bash
# Reject native string buffers cast directly from params[N]; SourcePawn passes
# a local address, not a physical pointer. Use NativeString()/LocalToPhysAddr.
set -euo pipefail
cd "$(dirname "$0")/.."
if grep -nE 'reinterpret_cast<char\s*\*>\s*\(\s*params\[' src plugins include 2>/dev/null; then
    echo "NATIVE-ABI FAIL: cast params[N] via LocalToPhysAddr/NativeString" >&2
    exit 1
fi
echo "NATIVE-ABI: OK"
