#!/usr/bin/env python3
"""Shared harness for the small Z3 contract models under verify/.

This is deliberately not a general verification framework. Each model encodes
one contract; this module only standardizes how a model is checked and how
counterexamples are printed.

Typical use:

    from z3_contract import Checker
    c = Checker()
    c.prove("dispatch is total", Or(chosen == 0, chosen == 2))
    c.prove_implies("avx2 requires osxsave",
                    [chosen == 2], And(avx2, osxsave))
    c.reachable("stop is reachable", [arg2 == "stop"])
    sys.exit(c.finish("distance contract"))
"""
from __future__ import annotations

from z3 import Not, Solver, sat as z3_sat, unsat as z3_unsat, unknown as z3_unknown


def _add(solver: Solver, assumptions) -> None:
    if isinstance(assumptions, (list, tuple, set)):
        solver.add(*assumptions)
    else:
        solver.add(assumptions)


class Checker:
    def __init__(self) -> None:
        self.failures = 0
        self.checks = 0

    def _pass(self, name: str) -> bool:
        self.checks += 1
        print(f"[PASS] {name}")
        return True

    def _fail(self, name: str, model=None) -> bool:
        self.checks += 1
        self.failures += 1
        print(f"[FAIL] {name}")
        if model is not None:
            print("       counterexample:", model)
        return False

    def _unknown(self, name: str) -> bool:
        self.checks += 1
        self.failures += 1
        print(f"[UNKNOWN] {name}")
        return False

    def prove(self, name: str, formula) -> bool:
        """Prove that `formula` is valid for every assignment."""
        solver = Solver()
        solver.add(Not(formula))
        result = solver.check()
        if result == z3_unsat:
            return self._pass(name)
        if result == z3_sat:
            return self._fail(name, solver.model())
        return self._unknown(name)

    def prove_implies(self, name: str, assumptions, goal) -> bool:
        """Prove `assumptions => goal`; assumptions may be an expression/list."""
        solver = Solver()
        _add(solver, assumptions)
        solver.add(Not(goal))
        result = solver.check()
        if result == z3_unsat:
            return self._pass(name)
        if result == z3_sat:
            return self._fail(name, solver.model())
        return self._unknown(name)

    def reachable(self, name: str, assumptions) -> bool:
        """Check that the assumptions have a model (a concrete counterexample)."""
        solver = Solver()
        _add(solver, assumptions)
        result = solver.check()
        if result == z3_sat:
            return self._pass(name)
        if result == z3_unsat:
            return self._fail(name)
        return self._unknown(name)

    def unreachable(self, name: str, assumptions) -> bool:
        """Check that the assumptions have no model (a dead/unreachable state)."""
        solver = Solver()
        _add(solver, assumptions)
        result = solver.check()
        if result == z3_unsat:
            return self._pass(name)
        if result == z3_sat:
            return self._fail(name, solver.model())
        return self._unknown(name)

    def info(self, text: str) -> None:
        print(f"[INFO] {text}")

    def finish(self, subject: str) -> int:
        if self.failures:
            print(f"\nFAILED: {self.failures}/{self.checks} checks failed: {subject}")
            return 1
        print(f"\nOK: {self.checks} checks passed: {subject}")
        return 0
