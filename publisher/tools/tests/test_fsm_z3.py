from __future__ import annotations

from gui_recon.checks.fsm import link_reachable, reachable_states
from gui_recon.model import Link
from tests.support import check, codes, make_fsm, registry


def _errors(issues):
    return [issue for issue in issues if issue.severity.value == "error"]


def test_green_fsm_has_no_errors() -> None:
    spec = make_fsm(
        "m",
        "a",
        states=("a", "b"),
        terminal=("b",),
        edges=[("go", "a", "b")],
    )
    issues = check(registry(fsms=[spec]))
    assert _errors(issues) == []
    assert codes(issues) == {"FSM_UNLINKED"}  # single FSM, info only


def test_z3_reachable_states_are_native_and_exact() -> None:
    spec = make_fsm(
        "m",
        "a",
        states=("a", "b", "c"),
        edges=[("go", "a", "b"), ("next", "b", "c")],
    )
    reachable, status = reachable_states(
        spec, tuple(spec.states), spec.transitions, 5000
    )
    assert status == "ok"
    assert reachable == {"a", "b", "c"}


def test_unreachable_state_is_reported() -> None:
    spec = make_fsm(
        "m",
        "a",
        states=("a", "b", "island"),
        edges=[("go", "a", "b")],
    )
    issues = check(registry(fsms=[spec]))
    assert "FSM_UNREACHABLE_STATE" in codes(issues)
    subjects = {issue.subject for issue in issues if issue.code == "FSM_UNREACHABLE_STATE"}
    assert "fsm:m:state:island" in subjects

    reachable, _ = reachable_states(spec, tuple(spec.states), spec.transitions, 5000)
    assert reachable == {"a", "b"}


def test_unreachable_transition_is_reported() -> None:
    spec = make_fsm(
        "m",
        "a",
        states=("a", "island", "goal"),
        edges=[("go", "a", "goal"), ("jump", "island", "goal")],
    )
    issues = check(registry(fsms=[spec]))
    assert "FSM_TRANSITION_UNREACHABLE" in codes(issues)


def test_nondeterministic_event_is_reported() -> None:
    spec = make_fsm(
        "m",
        "a",
        states=("a", "b", "c"),
        edges=[("go", "a", "b"), ("go", "a", "c")],
    )
    issues = check(registry(fsms=[spec]))
    assert "FSM_NONDETERMINISTIC" in codes(issues)


def test_bad_initial_state_is_reported() -> None:
    spec = make_fsm(
        "m", "ghost", states=("a", "b"), edges=[("go", "a", "b")]
    )
    issues = check(registry(fsms=[spec]))
    assert "FSM_BAD_INITIAL" in codes(issues)


def test_unknown_transition_state_is_reported() -> None:
    spec = make_fsm(
        "m", "a", states=("a", "b"), edges=[("go", "a", "z")]
    )
    issues = check(registry(fsms=[spec]))
    assert "FSM_UNKNOWN_STATE" in codes(issues)


def test_dead_end_state_is_reported() -> None:
    spec = make_fsm(
        "m", "a", states=("a", "b"), edges=[("go", "a", "b")]
    )
    issues = check(registry(fsms=[spec]))
    assert "FSM_DEAD_END" in codes(issues)


def test_terminal_state_egress_is_a_warning() -> None:
    spec = make_fsm(
        "m",
        "a",
        states=("a", "b"),
        terminal=("b",),
        edges=[("go", "a", "b"), ("back", "b", "a")],
    )
    issues = check(registry(fsms=[spec]))
    warnings = [issue for issue in issues if issue.code == "FSM_TERMINAL_HAS_EGRESS"]
    assert warnings and warnings[0].severity.value == "warning"


def test_missing_transition_action_is_reported() -> None:
    spec = make_fsm(
        "m",
        "a",
        states=("a", "b"),
        terminal=("b",),
        edges=[("go", "a", "b", "ghost.action")],
    )
    issues = check(registry(fsms=[spec]))
    assert "FSM_MISSING_ACTION" in codes(issues)


def test_fsm_without_events_is_reported() -> None:
    spec = make_fsm("m", "a", states=("a",))
    issues = check(registry(fsms=[spec]))
    assert "FSM_NO_EVENTS" in codes(issues)


def test_empty_state_declaration_is_reported() -> None:
    spec = make_fsm("m", "a", states=())
    issues = check(registry(fsms=[spec]))
    assert "FSM_EMPTY" in codes(issues)


def test_reachable_link_produces_no_issues() -> None:
    machine_a = make_fsm(
        "A", "a0", states=("a0", "a1"), terminal=("a1",), edges=[("go", "a0", "a1")]
    )
    machine_b = make_fsm(
        "B", "b0", states=("b0", "b1"), terminal=("b1",), edges=[("jump", "b0", "b1")]
    )
    issues = check(
        registry(
            fsms=[machine_a, machine_b],
            links=[Link(src="A.go", dst="B.jump")],
        )
    )
    assert issues == []
    assert link_reachable(machine_a, machine_b, "go", "jump", 5000) == (True, "sat")


def test_unreachable_link_is_reported() -> None:
    machine_a = make_fsm(
        "A", "a0", states=("a0", "a1"), terminal=("a1",), edges=[("go", "a0", "a1")]
    )
    # B's linked event only exists on b2, which no path reaches.
    machine_b = make_fsm(
        "B",
        "b0",
        states=("b0", "b1", "b2"),
        terminal=("b1",),
        edges=[("jump", "b2", "b1")],
    )
    issues = check(
        registry(
            fsms=[machine_a, machine_b],
            links=[Link(src="A.go", dst="B.jump")],
        )
    )
    assert "LINK_UNREACHABLE" in codes(issues)
    assert link_reachable(machine_a, machine_b, "go", "jump", 5000) == (False, "unsat")


def test_link_unknown_fsm_and_event_are_reported() -> None:
    machine_a = make_fsm(
        "A", "a0", states=("a0", "a1"), terminal=("a1",), edges=[("go", "a0", "a1")]
    )
    issues = check(
        registry(
            fsms=[machine_a],
            links=[
                Link(src="ghost.go", dst="A.nope"),
                Link(src="A.nosuch", dst="A.go"),
            ],
        )
    )
    assert "LINK_UNKNOWN_FSM" in codes(issues)
    assert "LINK_UNKNOWN_EVENT" in codes(issues)


def test_malformed_link_is_reported() -> None:
    machine_a = make_fsm(
        "A", "a0", states=("a0", "a1"), terminal=("a1",), edges=[("go", "a0", "a1")]
    )
    issues = check(
        registry(fsms=[machine_a], links=[Link(src="noseparator", dst="A.go")])
    )
    assert "LINK_BAD_FORMAT" in codes(issues)


def test_unlinked_severity_depends_on_fsm_count() -> None:
    one = make_fsm(
        "A", "a", states=("a", "b"), terminal=("b",), edges=[("go", "a", "b")]
    )
    two = make_fsm(
        "C", "c", states=("c", "d"), terminal=("d",), edges=[("go", "c", "d")]
    )
    single = [issue for issue in check(registry(fsms=[one])) if issue.code == "FSM_UNLINKED"]
    multiple = [
        issue
        for issue in check(registry(fsms=[one, two]))
        if issue.code == "FSM_UNLINKED"
    ]
    assert single[0].severity.value == "info"
    assert multiple[0].severity.value == "warning"
