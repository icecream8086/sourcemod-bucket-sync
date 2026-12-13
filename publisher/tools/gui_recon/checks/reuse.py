"""Capability overlap checks (heuristic; no clone detection)."""

from __future__ import annotations

from collections import defaultdict

from ..report import Issue, Severity, issue

_WARNING = Severity.WARNING


def check_reuse(registry, context) -> list[Issue]:
    issues: list[Issue] = []
    capabilities = [registry.capabilities[name] for name in sorted(registry.capabilities)]

    for left_index, left in enumerate(capabilities):
        for right in capabilities[left_index + 1 :]:
            left_tokens = set(left.provides)
            right_tokens = set(right.provides)
            if not left_tokens or not right_tokens:
                continue
            shared = sorted(left_tokens & right_tokens)
            if left_tokens == right_tokens:
                issues.append(
                    issue(
                        "REUSE_DUPLICATE",
                        _WARNING,
                        f"capability:{left.name}|{right.name}",
                        "both capabilities provide exactly the same tokens: "
                        + ", ".join(sorted(left_tokens)),
                        hint="merge them or split the responsibilities",
                    )
                )
            elif shared:
                issues.append(
                    issue(
                        "REUSE_OVERLAP",
                        _WARNING,
                        f"capability:{left.name}|{right.name}",
                        f"{len(shared)} shared capability token(s): " + ", ".join(shared),
                        hint="duplicate capability coverage across bundles",
                    )
                )

    issues.extend(_check_entity_op_owners(registry))
    return issues


def _check_entity_op_owners(registry) -> list[Issue]:
    """Same entity/op provided by different capabilities is a warning.

    This is the explicit entity/op statement of the generic overlap rule; the
    pairwise message above already lists the shared token, so we only add a
    token-oriented issue when it adds information (more than two owners).
    """

    owners: dict[str, set[str]] = defaultdict(set)
    for name in registry.capabilities:
        capability = registry.capabilities[name]
        for token in capability.provides:
            if ":" in token:
                owners[token].add(name)

    issues: list[Issue] = []
    for token in sorted(owners):
        names = sorted(owners[token])
        if len(names) > 2:
            issues.append(
                issue(
                    "REUSE_OVERLAP",
                    _WARNING,
                    f"capability-token:{token}",
                    f"entity/op token is provided by {len(names)} capabilities: "
                    + ", ".join(names),
                )
            )
    return issues
