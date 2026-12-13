import sys as _sys
_sys.__bsp_test_imports__ = list(getattr(_sys, "__bsp_test_imports__", [])) + ["com.example.declared"]

"""Fixture: declares a capability but never registers anything."""


class Plugin:
    manifest = None

    def activate(self, ctx) -> None:
        return None


plugin = Plugin()
