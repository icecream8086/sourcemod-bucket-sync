import sys as _sys
_sys.__bsp_test_imports__ = list(getattr(_sys, "__bsp_test_imports__", [])) + ["com.example.undeclared"]

"""Fixture: registers a validator its manifest never declared -> ContractMismatch."""

from bucket_publisher.domain.models import ValidationIssue


class Plugin:
    manifest = None

    def activate(self, ctx) -> None:
        class UndeclaredValidator:
            validator_id = "undeclared-validator"

            def validate(self, entry, ctx):
                return (ValidationIssue(code="plugin.undeclared.fixture"),)

        ctx.register_validator(UndeclaredValidator())

    def deactivate(self, reason) -> None:
        return None


plugin = Plugin()
