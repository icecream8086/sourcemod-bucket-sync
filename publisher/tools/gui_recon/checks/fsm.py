"""FSM checks: static sanity, Z3 reachability, product-automaton links.

Z3 is used only in this module (``z3.Fixedpoint`` for datalog reachability and
the product automaton).  Checks are pure functions over a :class:`Registry`.
"""

from __future__ import annotations

import re

import z3

from ..model import FSM, Transition
from ..report import Issue, Severity, issue

_SEVERITY_ERROR = Severity.ERROR
_SEVERITY_WARNING = Severity.WARNING
_SEVERITY_INFO = Severity.INFO


def check_fsm(registry, context) -> list[Issue]:
    """Run every FSM and link check, deterministically ordered."""

    issues: list[Issue] = []
    for name in sorted(registry.fsms):
        issues.extend(_check_one(registry, registry.fsms[name], context))
    for transition in registry.orphan_transitions:
        issues.append(
            issue(
                "FSM_ORPHAN_TRANSITION",
                _SEVERITY_WARNING,
                f"transition:{transition.event}",
                "transition is not declared inside an @fsm class; it is ignored",
                hint=transition.handler,
            )
        )
    issues.extend(_check_links(registry, context))
    issues.extend(_check_unlinked(registry))
    return issues


# ---------------------------------------------------------------------------
# one FSM
# ---------------------------------------------------------------------------
def _check_one(registry, fsm: FSM, context) -> list[Issue]:
    issues: list[Issue] = []
    label = f"fsm:{fsm.name}"

    if fsm.declared_states is not None and len(fsm.declared_states) == 0:
        issues.append(
            issue(
                "FSM_EMPTY",
                _SEVERITY_ERROR,
                label,
                "state list is empty; the FSM has no states to prove anything about",
                hint="remove states=[] or list the real states",
            )
        )
        return issues

    states = tuple(dict.fromkeys(fsm.states))  # dedupe, keep order
    state_set = set(states)

    if fsm.initial not in state_set:
        issues.append(
            issue(
                "FSM_BAD_INITIAL",
                _SEVERITY_ERROR,
                label,
                f"initial state {fsm.initial!r} is not in states {sorted(state_set)}",
            )
        )

    for terminal in fsm.terminal:
        if terminal not in state_set:
            issues.append(
                issue(
                    "FSM_UNKNOWN_STATE",
                    _SEVERITY_ERROR,
                    f"{label}:terminal:{terminal}",
                    f"terminal state {terminal!r} is not declared in states",
                )
            )

    for transition in fsm.transitions:
        for field_name, value in (("src", transition.src), ("dst", transition.dst)):
            if value not in state_set:
                issues.append(
                    issue(
                        "FSM_UNKNOWN_STATE",
                        _SEVERITY_ERROR,
                        f"{label}.{transition.event}",
                        f"transition {field_name} state {value!r} is not declared in states",
                        hint=transition.handler,
                    )
                )

    if not fsm.transitions:
        issues.append(
            issue(
                "FSM_NO_EVENTS",
                _SEVERITY_ERROR,
                label,
                "no @transition declared; the event set is empty",
            )
        )

    issues.extend(_check_nondeterminism(fsm))

    for transition in fsm.transitions:
        if transition.action and transition.action not in registry.actions:
            issues.append(
                issue(
                    "FSM_MISSING_ACTION",
                    _SEVERITY_ERROR,
                    f"{label}.{transition.event}",
                    f"transition action {transition.action!r} is not a registered @action",
                    hint=transition.handler,
                )
            )

    usable = [
        transition
        for transition in fsm.transitions
        if transition.src in state_set and transition.dst in state_set
    ]

    reachable: set[str] | None = None
    if fsm.initial in state_set and usable:
        reachable, status = reachable_states(fsm, states, usable, context.z3_timeout_ms)
        if reachable is None:
            issues.append(
                issue(
                    "FSM_Z3_UNKNOWN",
                    _SEVERITY_WARNING,
                    label,
                    f"Z3 returned unknown while proving reachability (status={status})",
                    hint="increase z3_timeout_ms or simplify the FSM",
                )
            )

    if reachable is not None:
        for state in states:
            if state not in reachable:
                issues.append(
                    issue(
                        "FSM_UNREACHABLE_STATE",
                        _SEVERITY_ERROR,
                        f"{label}:state:{state}",
                        "no transition path from the initial state reaches this state",
                        hint="add a transition into it or delete the state",
                    )
                )
        for transition in usable:
            if transition.src not in reachable:
                issues.append(
                    issue(
                        "FSM_TRANSITION_UNREACHABLE",
                        _SEVERITY_ERROR,
                        f"{label}.{transition.event}",
                        f"source state {transition.src!r} is unreachable, so the transition never fires",
                        hint=transition.handler,
                    )
                )
            elif transition.dst not in reachable:
                issues.append(
                    issue(
                        "FSM_TRANSITION_UNREACHABLE",
                        _SEVERITY_ERROR,
                        f"{label}.{transition.event}",
                        f"destination state {transition.dst!r} is unreachable",
                        hint=transition.handler,
                    )
                )

    # Dead ends / terminal egress do not need reachability to be meaningful.
    terminal_set = set(fsm.terminal)
    outgoing: dict[str, int] = {state: 0 for state in states}
    for transition in fsm.transitions:
        if transition.src in outgoing:
            outgoing[transition.src] += 1
    for state in states:
        if state not in terminal_set and outgoing[state] == 0:
            issues.append(
                issue(
                    "FSM_DEAD_END",
                    _SEVERITY_ERROR,
                    f"{label}:state:{state}",
                    "non-terminal state has no outgoing transition",
                    hint="add an exit transition or mark it terminal",
                )
            )
        if state in terminal_set and outgoing[state] > 0:
            issues.append(
                issue(
                    "FSM_TERMINAL_HAS_EGRESS",
                    _SEVERITY_WARNING,
                    f"{label}:state:{state}",
                    "terminal state has outgoing transitions",
                )
            )

    return issues


def _check_nondeterminism(fsm: FSM) -> list[Issue]:
    destinations: dict[tuple[str, str], set[str]] = {}
    for transition in fsm.transitions:
        destinations.setdefault((transition.src, transition.event), set()).add(
            transition.dst
        )
    issues: list[Issue] = []
    for (src, event), dsts in sorted(destinations.items()):
        if len(dsts) > 1:
            issues.append(
                issue(
                    "FSM_NONDETERMINISTIC",
                    _SEVERITY_ERROR,
                    f"fsm:{fsm.name}.{event}",
                    f"event {event!r} on state {src!r} leads to {sorted(dsts)}",
                )
            )
    return issues


# ---------------------------------------------------------------------------
# Z3 reachability
# ---------------------------------------------------------------------------
def reachable_states(
    fsm: FSM,
    states: tuple[str, ...],
    transitions: list[Transition],
    timeout_ms: int,
) -> tuple[set[str] | None, str]:
    """Native Z3 datalog reachability.

    ``reach(i) :- i == initial.``
    ``reach(dst) :- reach(src).``  for every transition.

    Returns ``(reachable, "ok")`` or ``(None, status)`` when Z3 is unknown.
    """

    index = {state: position for position, state in enumerate(states)}
    fixedpoint = z3.Fixedpoint()
    _set_timeout(fixedpoint, timeout_ms)

    reach = z3.Function(
        f"reach_{_sanitise(fsm.name)}", z3.IntSort(), z3.BoolSort()
    )
    fixedpoint.register_relation(reach)
    fixedpoint.rule(reach(z3.IntVal(index[fsm.initial])))
    for transition in transitions:
        fixedpoint.rule(
            reach(z3.IntVal(index[transition.dst])),
            reach(z3.IntVal(index[transition.src])),
        )

    reachable: set[str] = set()
    for state in states:
        result = fixedpoint.query(reach(z3.IntVal(index[state])))
        if result == z3.unsat:
            continue
        if result == z3.unknown:
            return None, "unknown"
        reachable.add(state)
    return reachable, "ok"


# ---------------------------------------------------------------------------
# cross-FSM links (product automaton)
# ---------------------------------------------------------------------------
def _check_links(registry, context) -> list[Issue]:
    issues: list[Issue] = []
    for link in registry.links:
        subject = f"link:{link.src}->{link.dst}"
        parsed_src = _parse_link_target(link.src)
        parsed_dst = _parse_link_target(link.dst)
        if parsed_src is None or parsed_dst is None:
            issues.append(
                issue(
                    "LINK_BAD_FORMAT",
                    _SEVERITY_ERROR,
                    subject,
                    "link endpoints must be '<fsm>.<event>'",
                    hint=link.handler,
                )
            )
            continue

        fsm_src_name, event_src = parsed_src
        fsm_dst_name, event_dst = parsed_dst
        fsm_src = registry.fsms.get(fsm_src_name)
        fsm_dst = registry.fsms.get(fsm_dst_name)

        missing = False
        for target, fsm_name, fsm in (
            ("src", fsm_src_name, fsm_src),
            ("dst", fsm_dst_name, fsm_dst),
        ):
            if fsm is None:
                issues.append(
                    issue(
                        "LINK_UNKNOWN_FSM",
                        _SEVERITY_ERROR,
                        subject,
                        f"link {target} references unknown FSM {fsm_name!r}",
                        hint=link.handler,
                    )
                )
                missing = True
        if missing:
            continue

        for target, event, fsm in (
            ("src", event_src, fsm_src),
            ("dst", event_dst, fsm_dst),
        ):
            if event not in fsm.events:
                issues.append(
                    issue(
                        "LINK_UNKNOWN_EVENT",
                        _SEVERITY_ERROR,
                        subject,
                        f"link {target} event {event!r} is not declared in FSM {fsm.name!r}",
                        hint=f"known events: {sorted(fsm.events)}",
                    )
                )
                missing = True
        if missing:
            continue

        enabled_src = sorted(
            {transition.src for transition in fsm_src.transitions if transition.event == event_src}
        )
        enabled_dst = sorted(
            {transition.src for transition in fsm_dst.transitions if transition.event == event_dst}
        )
        if not enabled_src or not enabled_dst:
            issues.append(
                issue(
                    "LINK_UNREACHABLE",
                    _SEVERITY_ERROR,
                    subject,
                    "one side of the link has no state where its event is enabled",
                )
            )
            continue

        satisfied, status = link_reachable(
            fsm_src, fsm_dst, event_src, event_dst, context.z3_timeout_ms
        )
        if satisfied is None:
            issues.append(
                issue(
                    "FSM_Z3_UNKNOWN",
                    _SEVERITY_WARNING,
                    subject,
                    f"Z3 returned unknown while checking the product automaton (status={status})",
                )
            )
            continue
        if not satisfied:
            issues.append(
                issue(
                    "LINK_UNREACHABLE",
                    _SEVERITY_ERROR,
                    subject,
                    "no reachable product state enables both events; the link never fires",
                    hint=(
                        f"{fsm_src.name}.{event_src} enabled in {enabled_src}; "
                        f"{fsm_dst.name}.{event_dst} enabled in {enabled_dst}"
                    ),
                )
            )
    return issues


def link_reachable(
    fsm_a: FSM,
    fsm_b: FSM,
    event_a: str,
    event_b: str,
    timeout_ms: int,
) -> tuple[bool | None, str]:
    """Build the product automaton in Z3 and ask whether the link can fire.

    Product state ``(a, b)``: A internal moves, B internal moves, and the
    synchronized move ``(a --event_a--> a', b --event_b--> b')``.  The link is
    reachable iff some reachable pair ``(a, b)`` has both events enabled.
    """

    states_a = tuple(dict.fromkeys(fsm_a.states))
    states_b = tuple(dict.fromkeys(fsm_b.states))
    if not states_a or not states_b:
        return False, "empty states"
    index_a = {state: position for position, state in enumerate(states_a)}
    index_b = {state: position for position, state in enumerate(states_b)}

    transitions_a = [
        transition
        for transition in fsm_a.transitions
        if transition.src in index_a and transition.dst in index_a
    ]
    transitions_b = [
        transition
        for transition in fsm_b.transitions
        if transition.src in index_b and transition.dst in index_b
    ]

    fixedpoint = z3.Fixedpoint()
    _set_timeout(fixedpoint, timeout_ms)

    pair = z3.Function(
        f"pair_{_sanitise(fsm_a.name)}_{_sanitise(fsm_b.name)}",
        z3.IntSort(),
        z3.IntSort(),
        z3.BoolSort(),
    )
    fixedpoint.register_relation(pair)

    var_a = z3.Var(0, z3.IntSort())
    var_b = z3.Var(1, z3.IntSort())

    fixedpoint.rule(pair(z3.IntVal(index_a[fsm_a.initial]), z3.IntVal(index_b[fsm_b.initial])))
    for transition in transitions_a:
        fixedpoint.rule(
            pair(z3.IntVal(index_a[transition.dst]), var_b),
            pair(z3.IntVal(index_a[transition.src]), var_b),
        )
    for transition in transitions_b:
        fixedpoint.rule(
            pair(var_a, z3.IntVal(index_b[transition.dst])),
            pair(var_a, z3.IntVal(index_b[transition.src])),
        )

    # Synchronised moves: both linked events fire in the same step.
    for transition_a in transitions_a:
        if transition_a.event != event_a:
            continue
        for transition_b in transitions_b:
            if transition_b.event != event_b:
                continue
            fixedpoint.rule(
                pair(
                    z3.IntVal(index_a[transition_a.dst]),
                    z3.IntVal(index_b[transition_b.dst]),
                ),
                pair(
                    z3.IntVal(index_a[transition_a.src]),
                    z3.IntVal(index_b[transition_b.src]),
                ),
            )

    enabled_a = z3.Function(
        f"enabled_{_sanitise(fsm_a.name)}_{_sanitise(event_a)}",
        z3.IntSort(),
        z3.BoolSort(),
    )
    enabled_b = z3.Function(
        f"enabled_{_sanitise(fsm_b.name)}_{_sanitise(event_b)}",
        z3.IntSort(),
        z3.BoolSort(),
    )
    fixedpoint.register_relation(enabled_a)
    fixedpoint.register_relation(enabled_b)
    for transition in transitions_a:
        if transition.event == event_a:
            fixedpoint.rule(enabled_a(z3.IntVal(index_a[transition.src])))
    for transition in transitions_b:
        if transition.event == event_b:
            fixedpoint.rule(enabled_b(z3.IntVal(index_b[transition.src])))

    link_ok = z3.Function(
        f"link_ok_{_sanitise(fsm_a.name)}_{_sanitise(fsm_b.name)}", z3.BoolSort()
    )
    fixedpoint.register_relation(link_ok)
    fixedpoint.rule(link_ok(), [pair(var_a, var_b), enabled_a(var_a), enabled_b(var_b)])

    result = fixedpoint.query(link_ok())
    if result == z3.sat:
        return True, "sat"
    if result == z3.unsat:
        return False, "unsat"
    return None, "unknown"


def _check_unlinked(registry) -> list[Issue]:
    if not registry.fsms or registry.links:
        return []
    severity = _SEVERITY_WARNING if len(registry.fsms) > 1 else _SEVERITY_INFO
    return [
        issue(
            "FSM_UNLINKED",
            severity,
            "links",
            f"{len(registry.fsms)} FSM(s) declared but no @link exists; "
            "cross-FSM reachability was skipped",
            hint="add @link('<fsm>.<event>', '<fsm>.<event>') if the machines interact",
        )
    ]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _parse_link_target(target: str) -> tuple[str, str] | None:
    if "." not in target:
        return None
    fsm_name, event = target.rsplit(".", 1)
    if not fsm_name or not event:
        return None
    return fsm_name, event


def _sanitise(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_]", "_", value)


def _set_timeout(fixedpoint: z3.Fixedpoint, timeout_ms: int) -> None:
    try:
        fixedpoint.set(timeout=int(timeout_ms))
    except z3.Z3Exception:  # pragma: no cover - older Z3 without the parameter
        pass
