"""Naming checks: duplicates, action conventions, dangling references, near-dupes."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Iterable

from ..report import Issue, Severity, issue

_ERROR = Severity.ERROR
_WARNING = Severity.WARNING
_INFO = Severity.INFO

SIMILARITY_THRESHOLD = 0.9


def check_names(registry, context) -> list[Issue]:
    issues: list[Issue] = []
    issues.extend(_check_duplicate_declarations(registry))
    issues.extend(_check_state_duplicates(registry))
    issues.extend(_check_action_names(registry, context))
    issues.extend(_check_dangling_references(registry))
    issues.extend(_check_similar_names(registry))
    return issues


# ---------------------------------------------------------------------------
# duplicates
# ---------------------------------------------------------------------------
def _occurrence_source(spec) -> str:
    return getattr(spec, "source", "") or getattr(spec, "handler", "")


def _check_duplicate_declarations(registry) -> list[Issue]:
    issues: list[Issue] = []
    groups = (
        ("entity", registry.entity_occurrences),
        ("component", registry.component_occurrences),
        ("fsm", registry.fsm_occurrences),
        ("action", registry.action_occurrences),
    )
    for kind, occurrences in groups:
        for name in sorted(occurrences):
            specs = occurrences[name]
            if len(specs) < 2:
                continue
            sources = sorted({source for source in map(_occurrence_source, specs) if source})
            issues.append(
                issue(
                    "NAME_DUPLICATE",
                    _ERROR,
                    f"{kind}:{name}",
                    f"declared {len(specs)} times",
                    hint=", ".join(sources),
                )
            )
    return issues


def _check_state_duplicates(registry) -> list[Issue]:
    issues: list[Issue] = []
    for fsm_name in sorted(registry.fsms):
        fsm = registry.fsms[fsm_name]
        declared = fsm.declared_states
        if not declared:
            continue
        seen: set[str] = set()
        duplicates: set[str] = set()
        for state in declared:
            if state in seen:
                duplicates.add(state)
            seen.add(state)
        for state in sorted(duplicates):
            issues.append(
                issue(
                    "NAME_DUPLICATE",
                    _ERROR,
                    f"fsm:{fsm_name}:state:{state}",
                    "state is listed more than once in the same FSM",
                )
            )
    return issues


# ---------------------------------------------------------------------------
# action conventions
# ---------------------------------------------------------------------------
def _check_action_names(registry, context) -> list[Issue]:
    issues: list[Issue] = []
    pattern = context.action_pattern
    compiled_cache: dict[str, re.Pattern[str] | None] = {}
    issues.extend(_check_pattern_compiles(pattern))
    for name in sorted(registry.actions):
        action = registry.actions[name]
        component = (
            registry.components.get(action.component) if action.component else None
        )
        if action.component and component is None:
            issues.append(
                issue(
                    "NAME_UNKNOWN_REF",
                    _ERROR,
                    f"action:{action.name}",
                    f"action references unknown component {action.component!r}",
                    hint=action.handler,
                )
            )
        regex = _compiled_pattern(pattern, component, compiled_cache)
        if regex is not None and regex.fullmatch(name) is None:
            issues.append(
                issue(
                    "NAME_BAD_ACTION",
                    _WARNING,
                    f"action:{name}",
                    f"action name does not match the configured pattern {pattern!r}",
                    hint=action.handler,
                )
            )
        elif component is not None and not name.startswith(component.name + "."):
            issues.append(
                issue(
                    "NAME_BAD_ACTION",
                    _WARNING,
                    f"action:{name}",
                    "action name must start with "
                    f"{component.name + '.'!r} for component kind {component.kind!r}",
                    hint=action.handler,
                )
            )
    return issues


def _check_pattern_compiles(pattern: str) -> list[Issue]:
    try:
        re.compile(pattern.replace("{component}", "x").replace("{screen}", "x"))
    except re.error as exc:
        return [
            issue(
                "NAME_BAD_PATTERN",
                _ERROR,
                f"config:{pattern}",
                f"action name pattern is not a valid regex: {exc}",
            )
        ]
    return []


def _compiled_pattern(
    pattern: str,
    component,
    cache: dict[str, re.Pattern[str] | None],
) -> re.Pattern[str] | None:
    token = re.escape(component.name) if component is not None else r"[A-Za-z_]\w*"
    resolved = pattern
    key = f"{component.name if component else ''}:{pattern}"
    if key in cache:
        return cache[key]
    if "{component}" in resolved or "{screen}" in resolved:
        resolved = resolved.replace("{component}", token).replace("{screen}", token)
    try:
        compiled: re.Pattern[str] | None = re.compile(resolved)
    except re.error:
        compiled = None
    cache[key] = compiled
    return compiled


# ---------------------------------------------------------------------------
# dangling references (entities owned by crud/action)
# ---------------------------------------------------------------------------
def _check_dangling_references(registry) -> list[Issue]:
    issues: list[Issue] = []
    for spec in registry.cruds:
        if spec.entity not in registry.entities:
            issues.append(
                issue(
                    "NAME_UNKNOWN_REF",
                    _ERROR,
                    f"crud:{spec.entity}:{spec.op}",
                    f"@crud references unknown entity {spec.entity!r}",
                    hint=spec.handler,
                )
            )
    for name in sorted(registry.actions):
        action = registry.actions[name]
        if action.entity and action.entity not in registry.entities:
            issues.append(
                issue(
                    "NAME_UNKNOWN_REF",
                    _ERROR,
                    f"action:{action.name}",
                    f"@action references unknown entity {action.entity!r}",
                    hint=action.handler,
                )
            )
    return issues


# ---------------------------------------------------------------------------
# near-duplicates
# ---------------------------------------------------------------------------
def _check_similar_names(registry) -> list[Issue]:
    issues: list[Issue] = []
    groups: tuple[tuple[str, Iterable[str]], ...] = (
        ("entity", registry.entities),
        ("component", registry.components),
        ("fsm", registry.fsms),
        ("action", registry.actions),
    )
    for kind, names in groups:
        issues.extend(_similar_pairs(kind, list(names)))
    for fsm_name in sorted(registry.fsms):
        fsm = registry.fsms[fsm_name]
        states = list(dict.fromkeys(fsm.states))
        issues.extend(_similar_pairs(f"fsm:{fsm_name}:state", states))
    return issues


def _similar_pairs(kind: str, names: list[str]) -> list[Issue]:
    issues: list[Issue] = []
    ordered = sorted(set(names))
    for left_index, left in enumerate(ordered):
        for right in ordered[left_index + 1 :]:
            ratio = SequenceMatcher(None, left, right).ratio()
            if ratio >= SIMILARITY_THRESHOLD:
                issues.append(
                    issue(
                        "NAME_SIMILAR",
                        _INFO,
                        f"{kind}:{left}|{right}",
                        f"names are {ratio:.3f} similar; is one of them a typo?",
                    )
                )
    return issues
