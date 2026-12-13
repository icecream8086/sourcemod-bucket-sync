"""Shared helpers for the gui-recon test suite."""

from __future__ import annotations

from typing import Iterable, Sequence

from gui_recon.checks import CheckContext, run_all
from gui_recon.collector import RegistryBuilder
from gui_recon.model import (
    Action,
    Capability,
    Component,
    Crud,
    Entity,
    FSM,
    Link,
    Transition,
)
from gui_recon.report import Issue


def make_fsm(
    name: str,
    initial: str,
    *,
    states: Sequence[str] | None = None,
    terminal: Sequence[str] = (),
    edges: Iterable[tuple] = (),
) -> FSM:
    """Build an FSM spec directly (bypassing decorators) for check unit tests."""

    spec = FSM(
        name=name,
        initial=initial,
        declared_states=tuple(states) if states is not None else None,
        terminal=tuple(terminal),
    )
    spec.transitions = [
        Transition(
            event=edge[0],
            src=edge[1],
            dst=edge[2],
            action=edge[3] if len(edge) > 3 else None,
            fsm=name,
        )
        for edge in edges
    ]
    return spec


def registry(
    *,
    entities: Iterable[Entity] = (),
    cruds: Iterable[Crud] = (),
    components: Iterable[Component] = (),
    actions: Iterable[Action] = (),
    fsms: Iterable[FSM] = (),
    links: Iterable[Link] = (),
    capabilities: Iterable[Capability] = (),
) -> object:
    builder = RegistryBuilder()
    for spec in entities:
        builder.add_entity(spec)
    for spec in cruds:
        builder.add_crud(spec)
    for spec in components:
        builder.add_component(spec)
    for spec in actions:
        builder.add_action(spec)
    for spec in fsms:
        builder.add_fsm(spec)
    for spec in links:
        builder.add_link(spec)
    for spec in capabilities:
        builder.add_capability(spec)
    return builder.build()


def check(
    target,
    *,
    action_pattern: str | None = None,
    z3_timeout_ms: int = 5000,
) -> list[Issue]:
    context = (
        CheckContext(z3_timeout_ms=z3_timeout_ms)
        if action_pattern is None
        else CheckContext(action_pattern=action_pattern, z3_timeout_ms=z3_timeout_ms)
    )
    return run_all(target, context)


def codes(issues: Iterable[Issue]) -> set[str]:
    return {item.code for item in issues}


def by_code(issues: Iterable[Issue], code: str) -> list[Issue]:
    return [item for item in issues if item.code == code]


def severities(issues: Iterable[Issue]) -> set[str]:
    return {item.severity.value for item in issues}
