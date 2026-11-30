# SHA-NI reference transform

- Upstream: https://github.com/noloader/SHA-Intrinsics (`sha256-x86.c`)
- Author: Jeffrey Walton; based on Intel and Sean Gulley (miTLS)
- License: public domain (stated in the source header)
- Vendored verbatim, except the test main is unused (no `TEST_MAIN` define).

Built into the same binary as the scalar path via
`__attribute__((target("sha,sse4.1,ssse3")))`; there is **no global -msha flag**
and no separate ISA artifact. The project calls it only after a CPUID SHA check,
so baseline CPUs stay scalar.
