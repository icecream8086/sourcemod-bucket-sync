import sys as _sys
_sys.__bsp_test_imports__ = list(getattr(_sys, "__bsp_test_imports__", [])) + ["com.example.badapi"]

"""Fixture: api_version = 2 must be rejected before import."""


class Plugin:
    manifest = None

    def activate(self, ctx) -> None:
        raise AssertionError("never reached")


plugin = Plugin()
