"""Check registry: run every checker against a collected Registry."""

from __future__ import annotations

from dataclasses import dataclass

from ..config import DEFAULT_ACTION_PATTERN
from ..report import Issue
from .crud import check_crud
from .fsm import check_fsm
from .names import check_names
from .reuse import check_reuse


@dataclass(frozen=True)
class CheckContext:
    """Knobs shared by the checks (from ``recon.toml`` or CLI flags)."""

    action_pattern: str = DEFAULT_ACTION_PATTERN
    z3_timeout_ms: int = 5000


def run_all(registry, context: CheckContext | None = None) -> list[Issue]:
    ctx = context or CheckContext()
    issues: list[Issue] = []
    issues.extend(check_fsm(registry, ctx))
    issues.extend(check_crud(registry, ctx))
    issues.extend(check_names(registry, ctx))
    issues.extend(check_reuse(registry, ctx))
    return issues


__all__ = [
    "CheckContext",
    "check_crud",
    "check_fsm",
    "check_names",
    "check_reuse",
    "run_all",
]
