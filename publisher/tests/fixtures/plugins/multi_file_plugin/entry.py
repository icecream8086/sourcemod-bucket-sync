import sys as _sys
_sys.__bsp_test_imports__ = list(getattr(_sys, "__bsp_test_imports__", [])) + ["com.example.multi"]

"""Fixture: multi-file plugin that uses relative imports only (R2-03)."""

from . import helpers
from .helpers import PREFIX


class Plugin:
    manifest = None

    def activate(self, ctx) -> None:
        assert PREFIX == "multi"
        ctx.register_validator(helpers.make_validator())

    def deactivate(self, reason) -> None:
        helpers.note_deactivate()


plugin = Plugin()
