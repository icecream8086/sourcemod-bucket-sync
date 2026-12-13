import sys as _sys
_sys.__bsp_test_imports__ = list(getattr(_sys, "__bsp_test_imports__", [])) + ["com.example.sqlite"]

"""Fixture: importing sqlite3 is a hard contract violation (ADR-020)."""

import sqlite3  # noqa: F401


class Plugin:
    manifest = None

    def activate(self, ctx) -> None:
        raise AssertionError("never reached")


plugin = Plugin()
