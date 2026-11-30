#!/usr/bin/env bash
# Post-link ABI gate for SourceMod extensions.
#
# Usage: check_extension_abi.sh <extension.so> [arch|auto] [glibc_max] [und_pattern]
#   arch:       32 | 64 | auto (default: auto)
#   glibc_max:  e.g. 2.31 (optional)
#   und_pattern: regex of project-internal symbols that must be resolved (optional)
#
# Fails when the artifact would be rejected by the game server boot:
#   - wrong ELF class
#   - dynamically linked libstdc++ (brings build-host CXXABI into the game)
#   - missing engine-provided tier0/vstdlib NEEDED entries
#   - GLIBC symbol version above the target ceiling
set -euo pipefail

so="${1:?usage: $0 <extension.so> [arch|auto] [glibc_max] [und_pattern]}"
arch="${2:-auto}"
glibc_max="${3:-}"
und_pattern="${4:-}"

fail() { printf 'ABI FAIL: %s\n' "$*" >&2; exit 1; }
note() { printf 'ABI: %s\n' "$*"; }

[[ -f "$so" ]] || fail "no such file: $so"

file_info="$(file -b "$so")"
note "file: $file_info"
case "$arch" in
    32)
        [[ "$file_info" == *"ELF 32-bit"* ]] || fail "expected ELF 32-bit, got: $file_info"
        ;;
    64)
        [[ "$file_info" == *"ELF 64-bit"* ]] || fail "expected ELF 64-bit, got: $file_info"
        ;;
    auto) ;;
    *) fail "arch must be 32, 64 or auto (got '$arch')" ;;
esac

needed="$(readelf -d "$so" | awk '/NEEDED/ { gsub(/[][]/, "", $5); print $5 }')"
note "NEEDED: $(printf '%s ' $needed)"

if grep -qx 'libstdc++.so.6' <<<"$needed"; then
    fail "dynamic libstdc++.so.6; rebuild with -static-libstdc++ (install libstdc++-static for 32-bit)"
fi
if grep -qx 'libgcc_s.so.1' <<<"$needed" && [[ "$arch" == "32" ]]; then
    : # harmless, libgcc_s is usually available; keep explicit for visibility
fi

for required in libtier0_srv.so libvstdlib_srv.so; do
    grep -qx "$required" <<<"$needed" ||
        fail "missing NEEDED $required (link ${required%.so} from the game SDK)"
done

if [[ -n "$glibc_max" ]]; then
    while read -r version; do
        [[ -n "$version" ]] || continue
        highest="$(printf '%s\n%s\n' "$glibc_max" "${version#GLIBC_}" | sort -V | tail -1)"
        if [[ "$highest" == "${version#GLIBC_}" && "$highest" != "$glibc_max" ]]; then
            fail "GLIBC symbol $version exceeds ceiling $glibc_max"
        fi
    done < <(readelf --version-info "$so" | grep -oE 'GLIBC_[0-9]+(\.[0-9]+)+' | sort -u)
fi

# A statically linked C++ runtime should not expose undefined CXXABI symbols.
if readelf --version-info "$so" | grep -q 'CXXABI_'; then
    fail "CXXABI version symbols present; expected static libstdc++ (no libstdc++.so.6)"
fi

# SDKExtension's lifecycle/vtable comes from the SDK's smsdk_ext.cpp. If a
# project forgets to compile it, the .so still links but sm exts load fails with
# "undefined symbol: SDKExtension::OnExtensionLoad...". Always reject it.
und_sdk=$(readelf -Ws "$so" 2>/dev/null || true)
if grep -qE 'UND.*_ZN12SDKExtension' <<<"$und_sdk"; then
    fail "unresolved SDKExtension symbols (link \${SM_SDK_DIR}/public/smsdk_ext.cpp)"
fi

# A shared library links successfully even with unresolved symbols; the server
# then fails at dlopen ("undefined symbol: ..."). If the project provides a
# regex (e.g. its C++ namespace), fail here instead of in production.
if [[ -n "$und_pattern" ]]; then
    und_project=$(readelf -Ws "$so" 2>/dev/null || true)
    if grep -qE "UND.*(${und_pattern})" <<<"$und_project"; then
        grep -E "UND.*(${und_pattern})" <<<"$und_project" | head -5 >&2 || true
        fail "unresolved project-internal symbols (pattern: ${und_pattern})"
    fi
fi

note "OK"
