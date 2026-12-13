import sys as _sys
_sys.__bsp_test_imports__ = list(getattr(_sys, "__bsp_test_imports__", [])) + ["com.example.widget"]

"""Fixture: creating a QWidget at import time is quarantined (section 2.1).

The AST gate rejects this file before it is ever executed, so the Qt import
below never runs during the host's test suite.
"""

from PySide6.QtWidgets import QWidget  # noqa: F401

WIDGET = QWidget()


class Plugin:
    manifest = None

    def activate(self, ctx) -> None:
        raise AssertionError("never reached")


plugin = Plugin()
