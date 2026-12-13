#!/usr/bin/env python3
"""Spec-level proofs for the distance primitive.

Models exact real arithmetic (not float rounding).  The scalar loop and the
vector formulation must compute the same value and be non-negative.

For bit-exact float equivalence, extend this file with IEEE-754 modeling or
use a translation-validation tool; the contract here is the mathematical core.
"""
import sys

from z3 import Reals

from z3_contract import Checker


def main() -> int:
    dx, dy, dz = Reals("dx dy dz")

    scalar = dx * dx + dy * dy + dz * dz
    # Vector lanes compute the same polynomial with a different association.
    vector = dz * dz + (dy * dy + dx * dx)

    c = Checker()
    c.prove("scalar == vector formulation", scalar == vector)
    c.prove("squared distance is non-negative", scalar >= 0)
    c.prove("symmetry: d(dx) == d(-dx)", (dx * dx) == ((-dx) * (-dx)))
    c.info("sqrt and float rounding are outside this model")
    return c.finish("distance primitive")


if __name__ == "__main__":
    sys.exit(main())
