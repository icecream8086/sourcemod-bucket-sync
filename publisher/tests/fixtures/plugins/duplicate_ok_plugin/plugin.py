import sys as _sys
_sys.__bsp_test_imports__ = list(getattr(_sys, "__bsp_test_imports__", [])) + ["com.example.ok"]

"""Fixture: same id as ``ok_plugin`` in a lower-precedence root (quarantined)."""


class Plugin:
    manifest = None

    def activate(self, ctx) -> None:
        raise AssertionError("a duplicate id must never be activated")


plugin = Plugin()
