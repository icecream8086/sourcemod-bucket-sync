import sys as _sys
_sys.__bsp_test_imports__ = list(getattr(_sys, "__bsp_test_imports__", [])) + ["com.example.raising"]

"""Fixture: activate() raises; the host quarantines it and keeps starting."""


class Plugin:
    manifest = None

    def activate(self, ctx) -> None:
        raise RuntimeError("boom: activate failed on purpose")


plugin = Plugin()
