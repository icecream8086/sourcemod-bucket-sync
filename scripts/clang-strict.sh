#!/usr/bin/env bash
# clang++-strict equivalent for CI / machines without a preinstalled wrapper.
# Install as `clang++-strict` in PATH, or point CMAKE_CXX_COMPILER at this file.
set -euo pipefail

CXX="${TEMPLATE_STRICT_REAL_CXX:-clang++}"
FLAGS=(-std=c++20 -Wall -Wextra -Wpedantic -Wconversion -Wshadow
       -Wnon-virtual-dtor -Woverloaded-virtual
       -Wdangling -Wdangling-gsl -Wreturn-stack-address
       -Warray-bounds -Warray-bounds-pointer-arithmetic
       -Wconditional-uninitialized
        -D_GLIBCXX_ASSERTIONS -fstack-protector-strong
        -fstrict-flex-arrays=3
        -fstack-clash-protection -fcf-protection=full
        -Werror)
# Legacy C-array/pointer code is not ready for -Wunsafe-buffer-usage globally;
# new modules can opt in explicitly.
if [ "${STRICT_UNSAFE_BUFFER:-0}" = "1" ]; then
    FLAGS+=(-Wunsafe-buffer-usage)
fi
if [ "${STRICT_NO_WERROR:-0}" = "1" ]; then
    FILTERED=()
    for flag in "${FLAGS[@]}"; do
        [ "$flag" = "-Werror" ] || FILTERED+=("$flag")
    done
    FLAGS=("${FILTERED[@]}")
fi

# Clang 23 promotes lifetime safety from the experimental frontend flag to
# -Wlifetime-safety. Existing reference-heavy APIs still emit
# -Wlifetime-safety-invalidation diagnostics; strict mode keeps them as errors.
# Set STRICT_LIFETIME_PERMISSIVE=1 to evaluate Clang 23 without failing on the
# known legacy diagnostics.
if printf 'int main(){return 0;}\n' | \
   "$CXX" -x c++ -std=c++20 -Wlifetime-safety -Werror -fsyntax-only - \
          >/dev/null 2>&1; then
    if [ "${STRICT_LIFETIME_PERMISSIVE:-0}" = "1" ]; then
        FLAGS+=(-Wlifetime-safety-permissive)
    else
        FLAGS+=(-Wlifetime-safety)
    fi
elif printf 'int main(){return 0;}\n' | \
     "$CXX" -x c++ -std=c++20 -Xclang -fexperimental-lifetime-safety \
            -fsyntax-only - >/dev/null 2>&1; then
    FLAGS+=(-Xclang -fexperimental-lifetime-safety)
fi

exec "$CXX" "${FLAGS[@]}" "$@"
