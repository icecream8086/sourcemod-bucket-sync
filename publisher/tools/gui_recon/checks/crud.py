"""CRUD coverage checks (set coverage, not runtime behaviour).

No UI concept is involved: ``@crud`` functions in a service module count exactly
like handlers mounted on a view.
"""

from __future__ import annotations

from collections import defaultdict

from ..model import CRUD_OPS, Crud
from ..report import Issue, Severity, issue

_ERROR = Severity.ERROR
_WARNING = Severity.WARNING
_INFO = Severity.INFO


def check_crud(registry, context) -> list[Issue]:
    issues: list[Issue] = []
    by_key: dict[tuple[str, str], list[Crud]] = defaultdict(list)
    for spec in registry.cruds:
        by_key[(spec.entity, spec.op)].append(spec)

    for entity_name in sorted(registry.entities):
        for op in CRUD_OPS:
            specs = by_key.get((entity_name, op), [])
            if not specs:
                issues.append(
                    issue(
                        "CRUD_MISSING_OP",
                        _ERROR,
                        f"entity:{entity_name}/{op}",
                        f"no @crud(entity={entity_name!r}, op={op!r}) handler is declared",
                        hint="implement it or mark one with waived_reason=...",
                    )
                )
                continue

            active = [spec for spec in specs if spec.waived_reason is None]
            if not active:
                reasons = sorted({spec.waived_reason or "" for spec in specs})
                issues.append(
                    issue(
                        "CRUD_WAIVED",
                        _WARNING,
                        f"entity:{entity_name}/{op}",
                        "operation is deliberately not implemented: "
                        + "; ".join(reason for reason in reasons if reason),
                    )
                )
                continue

            handlers = sorted({spec.handler for spec in active})
            if len(handlers) > 1:
                issues.append(
                    issue(
                        "CRUD_DUPLICATE_HANDLER",
                        _WARNING,
                        f"entity:{entity_name}/{op}",
                        f"{len(handlers)} handlers claim the same operation: "
                        + ", ".join(handlers),
                    )
                )

    issues.extend(_check_action_references(registry, by_key))
    issues.extend(_check_shared_handlers(registry))
    return issues


def _check_action_references(registry, by_key) -> list[Issue]:
    issues: list[Issue] = []
    for name in sorted(registry.actions):
        action = registry.actions[name]
        if action.op is None:
            continue
        subject = f"action:{action.name}"
        if action.entity is None:
            issues.append(
                issue(
                    "CRUD_ORPHAN_ACTION",
                    _ERROR,
                    subject,
                    f"action declares op={action.op!r} but no entity",
                    hint=action.handler,
                )
            )
            continue
        if action.entity not in registry.entities:
            issues.append(
                issue(
                    "CRUD_ORPHAN_ACTION",
                    _ERROR,
                    subject,
                    f"action references unknown entity {action.entity!r}",
                    hint=action.handler,
                )
            )
            continue
        if not by_key.get((action.entity, action.op)):
            issues.append(
                issue(
                    "CRUD_ORPHAN_ACTION",
                    _ERROR,
                    subject,
                    f"action references {action.entity}:{action.op} but no @crud handler exists",
                    hint=action.handler,
                )
            )
    return issues


def _check_shared_handlers(registry) -> list[Issue]:
    references: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for spec in registry.cruds:
        references[spec.handler].add((spec.entity, spec.op))
    issues: list[Issue] = []
    for handler in sorted(references):
        pairs = sorted(references[handler])
        if len(pairs) > 1:
            rendered = ", ".join(f"{entity}:{op}" for entity, op in pairs)
            issues.append(
                issue(
                    "CRUD_SHARED_HANDLER",
                    _INFO,
                    f"handler:{handler}",
                    f"one handler is reused for {len(pairs)} operations: {rendered}",
                )
            )
    return issues
