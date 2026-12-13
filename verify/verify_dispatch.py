#!/usr/bin/env python3
"""Prove the dispatch rule is safe.

Mirrors template_ext::SelectDistanceBatchFn:
    forceScalar               -> scalar (0)
    features.avx2 && osxsave  -> avx2   (2)
    otherwise                 -> scalar (0)
"""
import sys

from z3 import And, Bools, If, Implies, Not, Or

from z3_contract import Checker

SCALAR, AVX2 = 0, 2


def main() -> int:
    avx2, osxsave, sse42, force = Bools("avx2 osxsave sse42 force")
    chosen = If(force, SCALAR, If(And(avx2, osxsave), AVX2, SCALAR))

    c = Checker()
    c.prove("AVX2 path requires CPU+OS support",
            Implies(chosen == AVX2, And(avx2, osxsave)))
    c.prove("scalar path is used when unsupported or forced",
            Implies(chosen == SCALAR, Or(force, Not(And(avx2, osxsave)))))
    c.prove("selection is total (scalar or avx2)",
            Or(chosen == SCALAR, chosen == AVX2))
    c.prove("forcing scalar cannot select AVX2",
            Implies(force, chosen == SCALAR))
    c.prove("osxsave alone is not enough for AVX2",
            Implies(And(avx2, Not(osxsave)), chosen == SCALAR))

    # sse42 is intentionally allowed to be irrelevant to this primitive.
    c.info("sse42 is modeled but not used by this dispatch rule")
    return c.finish("distance dispatch")


if __name__ == "__main__":
    sys.exit(main())
