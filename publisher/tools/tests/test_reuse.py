from __future__ import annotations

from gui_recon.model import Capability
from tests.support import by_code, check, codes, registry


def test_overlapping_capabilities_are_a_warning() -> None:
    issues = check(
        registry(
            capabilities=[
                Capability("entry-read", provides=("Order:R",)),
                Capability("entry-write", provides=("Order:R", "Order:U")),
            ]
        )
    )
    overlaps = by_code(issues, "REUSE_OVERLAP")
    assert overlaps
    assert overlaps[0].severity.value == "warning"
    assert "Order:R" in overlaps[0].message


def test_identical_capabilities_are_reuse_duplicates() -> None:
    issues = check(
        registry(
            capabilities=[
                Capability("bucket-a", provides=("BucketProfile:C",)),
                Capability("bucket-b", provides=("BucketProfile:C",)),
            ]
        )
    )
    duplicates = by_code(issues, "REUSE_DUPLICATE")
    assert duplicates
    assert not by_code(issues, "REUSE_OVERLAP")


def test_disjoint_capabilities_are_green() -> None:
    issues = check(
        registry(
            capabilities=[
                Capability("fsm-reach", provides=("FSM:reachability",)),
                Capability("fsm-link", provides=("FSM:link",)),
                Capability("crud", provides=("CRUD:coverage",)),
            ]
        )
    )
    assert codes(issues) == set()


def test_entity_op_shared_by_three_capabilities_is_reported() -> None:
    issues = check(
        registry(
            capabilities=[
                Capability("a", provides=("MapEntry:C",)),
                Capability("b", provides=("MapEntry:C",)),
                Capability("c", provides=("MapEntry:C",)),
            ]
        )
    )
    token_issues = [
        issue
        for issue in by_code(issues, "REUSE_OVERLAP")
        if issue.subject.startswith("capability-token:")
    ]
    assert token_issues


def test_empty_provides_do_not_collide() -> None:
    issues = check(
        registry(
            capabilities=[
                Capability("a"),
                Capability("b"),
            ]
        )
    )
    assert codes(issues) == set()
