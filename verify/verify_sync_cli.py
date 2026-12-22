#!/usr/bin/env python3
"""Z3 model of the canonical `sync` CLI grammar and compatibility layer.

Spec: docs/COMMANDS.md
Impl: plugins/bucket_sync.sp (HandleSync)

Round 3 converged the command surface to:

    sync start [--force] [--] [selector]
    sync status [--watch] [--] [selector]
    sync watch [stop]
    sync cancel
    sync clean [--] [selector]
    sync prune [--] [dest]
    sync reload
    sync resetconf yes do as i say
    sync help

Bare `sync` remains the short form of `sync start`. The old spellings are
normalized inside the same compatibility layer and are not shown by help.
This model checks the documented action mapping, option/terminator rules,
watch compatibility, resetconf's exact-phrase gate and the no-argument gates.
It is an abstract grammar model, not a SourcePawn interpreter.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass

from z3 import And, Bool, If, Implies, Int, Not, Or, String, StringVal

from z3_contract import Checker

HELP, START, STATUS, WATCH, CANCEL, CLEAN, PRUNE, RELOAD, RESETCONF, UNKNOWN = range(10)
ACTION_NAMES = {
    HELP: "help",
    START: "start",
    STATUS: "status",
    WATCH: "watch",
    CANCEL: "cancel",
    CLEAN: "clean",
    PRUNE: "prune",
    RELOAD: "reload",
    RESETCONF: "resetconf",
    UNKNOWN: "unknown",
}
PENDING_ALL, PENDING_MAP, PENDING_NONE = range(3)


def v(text: str):
    return StringVal(text)


def action(arg):
    """Canonical action after one compatibility-normalization pass."""
    return If(Or(arg == v("help"), arg == v("?")), HELP,
           If(Or(arg == v("start"), arg == v("force"), arg == v("map"),
                 arg == v("")), START,
           If(arg == v("status"), STATUS,
           If(arg == v("watch"), WATCH,
           If(Or(arg == v("cancel"), arg == v("stop")), CANCEL,
           If(Or(arg == v("clean"), arg == v("cleanup")), CLEAN,
           If(arg == v("prune"), PRUNE,
           If(arg == v("reload"), RELOAD,
           If(arg == v("resetconf"), RESETCONF, UNKNOWN)))))))))


@dataclass(frozen=True)
class Row:
    name: str
    arg: str
    expected: int


# Canonical commands first, then the accepted compatibility spellings.
SPEC = [
    Row("sync", "", START),
    Row("sync start", "start", START),
    Row("sync status", "status", STATUS),
    Row("sync watch", "watch", WATCH),
    Row("sync cancel", "cancel", CANCEL),
    Row("sync clean", "clean", CLEAN),
    Row("sync prune", "prune", PRUNE),
    Row("sync reload", "reload", RELOAD),
    Row("sync resetconf", "resetconf", RESETCONF),
    Row("sync help", "help", HELP),
    # Compatibility spellings; all pass through the same normalization.
    Row("sync force (legacy -> start --force)", "force", START),
    Row("sync map (legacy -> start --selector)", "map", START),
    Row("sync ? (legacy -> help)", "?", HELP),
    Row("sync stop (legacy -> cancel)", "stop", CANCEL),
    Row("sync cleanup (legacy -> clean)", "cleanup", CLEAN),
]


def check_actions(c: Checker) -> None:
    for row in SPEC:
        c.prove(f"{row.name} maps to {ACTION_NAMES[row.expected]}",
                action(v(row.arg)) == row.expected)
    for bogus in ("bogus", "startx", "statuses", "watchdog"):
        c.prove(f"unknown command {bogus!r} is rejected",
                action(v(bogus)) == UNKNOWN)


def start_accepted(force_opt, terminated, operand_present, leading_dash,
                   unknown_opt):
    """Acceptance rule encoded by ParseStartTail().

    - options before `--` are limited to --force; anything else starting '-'
      is an unknown option;
    - an operand may be omitted;
    - a dash-leading operand is only accepted after the `--` terminator;
    - `--force` and a selector are orthogonal and may be combined.
    """
    return And(Not(unknown_opt),
               Implies(And(operand_present, Not(terminated)),
                       Not(leading_dash)))


def status_accepted(unknown_opt, terminated, operand_present, leading_dash):
    """Same tail rule with --watch as the only leading option."""
    return And(Not(unknown_opt),
               Implies(And(operand_present, Not(terminated)),
                       Not(leading_dash)))


def check_start_rules(c: Checker) -> None:
    force, term, operand, dash, unknown = (
        Bool("start_force_opt"), Bool("start_terminated"),
        Bool("start_operand_present"), Bool("start_leading_dash"),
        Bool("start_unknown_opt"))
    accepted = start_accepted(force, term, operand, dash, unknown)

    c.prove_implies("unknown start option is rejected",
                    [unknown], Not(accepted))
    c.prove_implies("dash-leading selector requires --",
                    [operand, dash, Not(term)], Not(accepted))
    c.prove_implies("-- accepts a dash-leading selector",
                    [operand, dash, term, Not(unknown)], accepted)
    c.prove_implies("--force alone is accepted",
                    [force, Not(operand), Not(unknown)], accepted)
    c.prove_implies("--force combines with a selector",
                    [force, operand, Not(dash), Not(unknown)], accepted)
    c.prove_implies("--force combines with -- and a dash-leading selector",
                    [force, operand, dash, term, Not(unknown)], accepted)
    c.reachable("force without selector is representable",
                [force, Not(operand), accepted])
    c.reachable("force with selector is representable",
                [force, operand, Not(dash), accepted])
    c.prove_implies("selector alone is accepted",
                    [operand, Not(dash), Not(force), Not(unknown)], accepted)


def check_status_rules(c: Checker) -> None:
    watch, term, operand, dash, unknown = (
        Bool("status_watch_opt"), Bool("status_terminated"),
        Bool("status_operand_present"), Bool("status_leading_dash"),
        Bool("status_unknown_opt"))
    accepted = status_accepted(unknown, term, operand, dash)
    usable = And(accepted, Not(And(watch, operand)))

    c.prove_implies("status selector alone is accepted",
                    [operand, Not(dash), Not(watch), Not(unknown)], accepted)
    c.prove_implies("status --watch alone is accepted",
                    [watch, Not(operand), Not(unknown)], usable)
    c.prove_implies("status --watch with selector is rejected as usage",
                    [watch, operand, Not(unknown)], Not(usable))
    c.prove_implies("status -- accepts a dash-leading selector",
                    [operand, dash, term, Not(unknown), Not(watch)], accepted)
    c.prove_implies("status rejects a dash-leading selector without --",
                    [operand, dash, Not(term)], Not(accepted))
    c.reachable("watch and selector are separately reachable",
                [watch, Not(operand), usable])
    c.reachable("status selector without watch is reachable",
                [operand, Not(watch), usable])


def watch_tail_mode(tail):
    """Canonical watch start/stop plus the accepted compatibility words."""
    stop = Or(tail == v("stop"), tail == v("off"),
              tail == v("status stop"), tail == v("status off"))
    start = Or(tail == v(""), tail == v("status"))
    return If(stop, 2, If(start, 1, 0))  # 2 stop, 1 start, 0 usage


def check_watch_compat(c: Checker) -> None:
    c.prove("canonical 'watch' starts polling",
            watch_tail_mode(v("")) == 1)
    c.prove("canonical 'watch stop' stops polling",
            watch_tail_mode(v("stop")) == 2)
    c.prove("legacy 'watch status' equals canonical 'watch'",
            watch_tail_mode(v("status")) == watch_tail_mode(v("")))
    c.prove("legacy 'watch off' equals canonical 'watch stop'",
            watch_tail_mode(v("off")) == watch_tail_mode(v("stop")))
    tail_arg = String("watch_tail")
    c.prove_implies("unknown watch argument is usage, not polling",
                    [Not(Or(tail_arg == v(""), tail_arg == v("status"),
                            tail_arg == v("stop"), tail_arg == v("off"),
                            tail_arg == v("status stop"),
                            tail_arg == v("status off")))],
                    watch_tail_mode(tail_arg) == 0)


def check_resetconf_gate(c: Checker) -> None:
    args, tail = Int("rc_args"), String("rc_tail")
    gate = And(args == 6, tail == v("yes do as i say"))

    c.prove_implies("resetconf exact phrase accepted",
                    [args == 6, tail == v("yes do as i say")], gate)
    c.prove_implies("resetconf missing token rejected",
                    [args == 5, tail == v("yes do as i say")], Not(gate))
    c.prove_implies("resetconf extra token rejected",
                    [args == 7, tail == v("yes do as i say")], Not(gate))
    c.prove_implies("resetconf wrong phrase rejected",
                    [args == 6, tail == v("yes")], Not(gate))


def check_no_arg_commands(c: Checker) -> None:
    tail = String("noarg_tail")
    outcome = If(tail == v(""), 1, 0)  # 1 accepted, 0 usage
    # no-arg branches accept only an empty joined tail.
    c.prove_implies("help with trailing words is usage",
                    [tail != v("")], outcome == 0)
    c.prove_implies("empty tail is accepted by no-arg commands",
                    [tail == v("")], outcome == 1)
    c.info("help/cancel/reload require an empty rejoined tail")


def check_start_kinds(c: Checker) -> None:
    """Model how Start/StartKey/PENDING_* are chosen after parsing."""
    force, selector_present, delayed = (
        Bool("kind_force"), Bool("kind_selector"), Bool("kind_delayed"))
    # Delayed pending wait is used only for non-forced starts that pass the
    # player gate immediately; forced runs call the native right away.
    mode = If(Not(force) & delayed,
              If(selector_present, PENDING_MAP, PENDING_ALL), PENDING_NONE)
    c.prove_implies("forced start never creates a pending wait",
                    [force], mode == PENDING_NONE)
    c.prove_implies("delayed selected start uses PENDING_MAP",
                    [Not(force), delayed, selector_present],
                    mode == PENDING_MAP)
    c.prove_implies("delayed all-entries start uses PENDING_ALL",
                    [Not(force), delayed, Not(selector_present)],
                    mode == PENDING_ALL)
    c.reachable("forced selected start is representable",
                [force, selector_present, mode == PENDING_NONE])


def main() -> int:
    c = Checker()
    check_actions(c)
    check_start_rules(c)
    check_status_rules(c)
    check_watch_compat(c)
    check_resetconf_gate(c)
    check_no_arg_commands(c)
    check_start_kinds(c)
    return c.finish("canonical sync CLI contract")


if __name__ == "__main__":
    sys.exit(main())
