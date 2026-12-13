"""Sibling module reached through ``from . import helpers``."""

from bucket_publisher.domain.models import Severity, ValidationIssue

PREFIX = "multi"
DEACTIVATIONS = []


def make_validator():
    class MultiValidator:
        validator_id = "multi-validator"

        def validate(self, entry, ctx):
            return (
                ValidationIssue(code="plugin.multi.fixture", severity=Severity.WARNING),
            )

    return MultiValidator()


def note_deactivate() -> None:
    DEACTIVATIONS.append(1)
