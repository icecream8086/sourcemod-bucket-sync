#!/usr/bin/env python3
"""Rough coverage matrix for the `sync` CLI.

This is deliberately coarser than verify_sync_cli.py: it models

  * the native RunState / player gate / worker gate in extension.cpp
  * the plugin's response selection for each native result
  * every HandleSync sub-branch reachable via some token sequence

It is a coverage check, not a proof that SourcePawn executes the branch.
"""
from __future__ import annotations

import sys

from z3 import And, Bool, If, Int, Not, Or, String, StringVal

from z3_contract import Checker

# extension.cpp RunState
IDLE, RUNNING, CANCELLING, MAINTENANCE = range(4)
STATE_NAMES = {
    IDLE: "idle",
    RUNNING: "running",
    CANCELLING: "cancelling",
    MAINTENANCE: "maintenance",
}

# BucketSync_Start / StartKey result codes
REFUSED, STARTED, ALREADY, FAILED = 0, 1, 2, -1

# plugin reply selected in StartSync()
REPLY_STARTED, REPLY_ALREADY, REPLY_REFUSED, REPLY_FAILED = range(4)


def v(text: str):
    return StringVal(text)


def start_result(state, force, players, worker):
    """Mirror BucketSyncExtension::StartFiltered.

    The player gate is evaluated **before** the RunController busy check:
    `if (!force && !players_.IsEmpty()) return 0;` comes first and the
    `state_ != State::Idle -> 2` check happens inside RunController::Start.
    A busy controller on a server with players therefore reports "refused"
    (0), not "busy" (2). The previous revision of this model had the two
    checks swapped, so it asserted a property the implementation does not
    have; `check_start_gate` now pins the real order down.
    """
    return If(And(Not(force), players), REFUSED,
              If(state != IDLE, ALREADY,
                 If(Not(worker), FAILED, STARTED)))


def maintenance_result(state, worker):
    """Mirror Clean/Prune/ResetConf: only Idle and a worker may queue."""
    return If(And(state == IDLE, worker), STARTED, FAILED)


def start_reply(result):
    """Mirror StartSync(): 1 started, 2 already, 0 refused, else failed."""
    return If(result == STARTED, REPLY_STARTED,
              If(result == ALREADY, REPLY_ALREADY,
                 If(result == REFUSED, REPLY_REFUSED, REPLY_FAILED)))


# HandleSync sub-branches after the Round 3 grammar convergence.
(HELP, HELP_USAGE, CANCEL, CANCEL_USAGE, CLEAN_ALL, CLEAN_KEY, CLEAN_USAGE,
 PRUNE_ALL, PRUNE_KEY, PRUNE_USAGE,
 START_ALL, START_SELECTED, FORCE_ALL, FORCE_SELECTED, START_USAGE,
 WATCH_START, WATCH_STOP, WATCH_USAGE,
 RESET_OK, RESET_REFUSED, RELOAD, RELOAD_USAGE,
 STATUS_ALL, STATUS_WATCH, STATUS_SINGLE, STATUS_MISS, STATUS_USAGE,
 UNKNOWN) = range(28)

BRANCH_NAMES = {
    HELP: "help",
    HELP_USAGE: "help(usage)",
    CANCEL: "cancel",
    CANCEL_USAGE: "cancel(usage)",
    CLEAN_ALL: "clean(all)",
    CLEAN_KEY: "clean(key)",
    CLEAN_USAGE: "clean(usage)",
    PRUNE_ALL: "prune(all)",
    PRUNE_KEY: "prune(key)",
    PRUNE_USAGE: "prune(usage)",
    START_ALL: "start(all)",
    START_SELECTED: "start(selected)",
    FORCE_ALL: "start(force all)",
    FORCE_SELECTED: "start(force selected)",
    START_USAGE: "start(usage)",
    WATCH_START: "watch(start)",
    WATCH_STOP: "watch(stop)",
    WATCH_USAGE: "watch(usage)",
    RESET_OK: "resetconf(ok)",
    RESET_REFUSED: "resetconf(refused)",
    RELOAD: "reload",
    RELOAD_USAGE: "reload(usage)",
    STATUS_ALL: "status(all)",
    STATUS_WATCH: "status(watch)",
    STATUS_SINGLE: "status(single)",
    STATUS_MISS: "status(no-match)",
    STATUS_USAGE: "status(usage)",
    UNKNOWN: "unknown",
}


def impl_branch(arg, tail, args, index_found, parse_invalid, force_flag,
                watch_flag, selector_present, operand_invalid,
                operand_present):
    """Mirror the if-chain in HandleSync after canonical normalization."""
    stop = Or(tail == v("off"), tail == v("stop"),
              tail == v("status stop"), tail == v("status off"))
    is_force = arg == v("force")
    is_map = arg == v("map")
    start_invalid = If(is_force, tail != v(""),
                       If(is_map, tail == v(""), parse_invalid))
    effective_force = If(is_force, True,
                         If(is_map, False, force_flag))
    effective_selector = If(is_map, True,
                            If(is_force, False, selector_present))
    start_branch = If(start_invalid, START_USAGE,
                      If(effective_force,
                         If(effective_selector, FORCE_SELECTED, FORCE_ALL),
                         If(effective_selector, START_SELECTED, START_ALL)))
    status_usage = Or(parse_invalid, And(selector_present, watch_flag))
    return If(Or(arg == v("help"), arg == v("?")),
              If(tail == v(""), HELP, HELP_USAGE),
           If(Or(arg == v("cancel"), arg == v("stop")),
              If(tail == v(""), CANCEL, CANCEL_USAGE),
           If(Or(arg == v("clean"), arg == v("cleanup")),
              If(operand_invalid, CLEAN_USAGE,
                 If(operand_present, CLEAN_KEY, CLEAN_ALL)),
           If(arg == v("prune"),
              If(operand_invalid, PRUNE_USAGE,
                 If(operand_present, PRUNE_KEY, PRUNE_ALL)),
           If(Or(arg == v(""), arg == v("start"), arg == v("force"),
                 arg == v("map")), start_branch,
           If(arg == v("status"),
              If(status_usage, STATUS_USAGE,
                 If(watch_flag, STATUS_WATCH,
                    If(selector_present,
                       If(index_found, STATUS_SINGLE, STATUS_MISS),
                       STATUS_ALL))),
           If(arg == v("watch"),
              If(stop, WATCH_STOP,
                 If(Or(tail == v(""), tail == v("status")),
                    WATCH_START, WATCH_USAGE)),
           If(arg == v("resetconf"),
              If(And(args == 6, tail == v("yes do as i say")),
                 RESET_OK, RESET_REFUSED),
           If(arg == v("reload"),
              If(tail == v(""), RELOAD, RELOAD_USAGE),
              UNKNOWN)))))))))


def check_start_gate(c: Checker) -> None:
    state, force, players, worker = (
        Int("start_state"), Bool("start_force"), Bool("start_players"),
        Bool("start_worker"))
    result = start_result(state, force, players, worker)

    # Gate order (mirrors extension.cpp StartFiltered).
    c.prove_implies("players + !force refuses even while busy",
                    [state == RUNNING, players, Not(force)], result == REFUSED)
    c.prove_implies("busy is reported when no players are on the server",
                    [state == RUNNING, Not(players)], result == ALREADY)
    c.unreachable("busy is not reported before the player gate",
                  [state == RUNNING, players, Not(force), result == ALREADY])
    c.prove_implies("forced start skips the player gate but not the busy check",
                    [state == RUNNING, players, force], result == ALREADY)
    c.prove_implies("idle + players + !force refuses",
                    [state == IDLE, players, Not(force)], result == REFUSED)
    c.prove_implies("idle + players + force starts",
                    [state == IDLE, players, force, worker], result == STARTED)
    c.prove_implies("idle + no players starts",
                    [state == IDLE, Not(players), worker], result == STARTED)
    c.prove_implies("no worker reports failure",
                    [state == IDLE, Not(worker), Not(players)], result == FAILED)
    c.prove_implies("player gate precedes worker failure",
                    [state == IDLE, players, Not(force), Not(worker)],
                    result == REFUSED)
    c.prove("start result is total",
            Or(result == STARTED, result == ALREADY,
               result == REFUSED, result == FAILED))


def check_maintenance_gate(c: Checker) -> None:
    state, worker = Int("maint_state"), Bool("maint_worker")
    result = maintenance_result(state, worker)

    c.prove_implies("idle + worker queues maintenance",
                    [state == IDLE, worker], result == STARTED)
    c.prove_implies("non-idle refuses maintenance",
                    [state != IDLE], result == FAILED)
    c.prove_implies("missing worker refuses maintenance",
                    [state == IDLE, Not(worker)], result == FAILED)


def check_reply_mapping(c: Checker) -> None:
    result = Int("reply_result")
    reply = start_reply(result)
    c.prove("start reply is total",
            Or(reply == REPLY_STARTED, reply == REPLY_ALREADY,
               reply == REPLY_REFUSED, reply == REPLY_FAILED))
    c.prove_implies("1 -> started", [result == STARTED],
                    reply == REPLY_STARTED)
    c.prove_implies("2 -> already", [result == ALREADY],
                    reply == REPLY_ALREADY)
    c.prove_implies("0 -> refused", [result == REFUSED],
                    reply == REPLY_REFUSED)
    c.prove_implies("-1 -> failed", [result == FAILED],
                    reply == REPLY_FAILED)


def check_branch_reachability(c: Checker) -> None:
    """Every branch inside HandleSync must be reachable by some input."""
    arg = String("branch_arg")
    tail = String("branch_tail")
    args = Int("branch_args")
    index_found = Bool("branch_index_found")
    parse_invalid = Bool("branch_parse_invalid")
    force_flag = Bool("branch_force_flag")
    watch_flag = Bool("branch_watch_flag")
    selector_present = Bool("branch_selector_present")
    operand_invalid = Bool("branch_operand_invalid")
    operand_present = Bool("branch_operand_present")
    branch = impl_branch(arg, tail, args, index_found, parse_invalid,
                         force_flag, watch_flag, selector_present,
                         operand_invalid, operand_present)

    witnesses = [
        (HELP, [args == 1, arg == v("help"), tail == v("")]),
        (HELP_USAGE, [args == 2, arg == v("help"), tail == v("extra")]),
        (CANCEL, [args == 1, arg == v("cancel"), tail == v("")]),
        (CANCEL_USAGE, [args == 2, arg == v("cancel"), tail == v("extra")]),
        (CLEAN_ALL, [args == 1, arg == v("clean"), tail == v(""),
                     Not(operand_invalid), Not(operand_present)]),
        (CLEAN_KEY, [args == 2, arg == v("clean"), tail == v("a.vpk"),
                     Not(operand_invalid), operand_present]),
        (CLEAN_USAGE, [args == 2, arg == v("clean"), tail == v("--bad"),
                       operand_invalid]),
        (PRUNE_ALL, [args == 1, arg == v("prune"), tail == v(""),
                     Not(operand_invalid), Not(operand_present)]),
        (PRUNE_KEY, [args == 2, arg == v("prune"), tail == v("a.vpk"),
                     Not(operand_invalid), operand_present]),
        (PRUNE_USAGE, [args == 2, arg == v("prune"), tail == v("--bad"),
                       operand_invalid]),
        (START_ALL, [args == 0, arg == v(""), tail == v(""),
                     Not(parse_invalid), Not(force_flag),
                     Not(selector_present)]),
        (START_SELECTED, [args == 2, arg == v("start"), tail == v("a.vpk"),
                          Not(parse_invalid), Not(force_flag),
                          selector_present]),
        (FORCE_ALL, [args == 1, arg == v("force"), tail == v("")]),
        (FORCE_SELECTED, [args == 4, arg == v("start"),
                          tail == v("--force -- a.vpk"),
                          Not(parse_invalid), force_flag,
                          selector_present]),
        (START_USAGE, [args == 2, arg == v("start"), tail == v("-bad"),
                       parse_invalid]),
        (WATCH_START, [args == 1, arg == v("watch"), tail == v("")]),
        (WATCH_STOP, [args == 2, arg == v("watch"), tail == v("stop")]),
        (WATCH_USAGE, [args == 2, arg == v("watch"), tail == v("bogus")]),
        (RESET_OK, [args == 6, arg == v("resetconf"),
                    tail == v("yes do as i say")]),
        (RESET_REFUSED, [args == 5, arg == v("resetconf"),
                         tail == v("yes do as i say")]),
        (RELOAD, [args == 1, arg == v("reload"), tail == v("")]),
        (RELOAD_USAGE, [args == 2, arg == v("reload"), tail == v("extra")]),
        (STATUS_ALL, [args == 1, arg == v("status"), tail == v(""),
                      Not(parse_invalid), Not(watch_flag),
                      Not(selector_present)]),
        (STATUS_WATCH, [args == 2, arg == v("status"), tail == v("--watch"),
                        Not(parse_invalid), watch_flag,
                        Not(selector_present)]),
        (STATUS_SINGLE, [args == 2, arg == v("status"), tail == v("a.vpk"),
                         Not(parse_invalid), Not(watch_flag),
                         selector_present, index_found]),
        (STATUS_MISS, [args == 2, arg == v("status"), tail == v("missing"),
                       Not(parse_invalid), Not(watch_flag),
                       selector_present, Not(index_found)]),
        (STATUS_USAGE, [args == 2, arg == v("status"), tail == v("-bad"),
                        parse_invalid]),
        (UNKNOWN, [args == 1, arg == v("bogus"), tail == v("")]),
    ]
    for value, constraints in witnesses:
        c.reachable(f"branch reachable: {BRANCH_NAMES[value]}",
                    [branch == value, *constraints])

    # Guard behaviour that is easy to regress.
    c.prove_implies("map without key is usage, not start",
                    [arg == v("map"), tail == v("")],
                    branch == START_USAGE)
    c.prove_implies("watch invalid arg is usage, not status",
                    [arg == v("watch"), tail == v("bogus")],
                    branch == WATCH_USAGE)
    c.prove_implies("resetconf incomplete is refused",
                    [arg == v("resetconf"), args == 5],
                    branch == RESET_REFUSED)
    c.prove_implies("status missing key reports no match",
                    [arg == v("status"), tail != v(""), Not(index_found),
                     Not(parse_invalid), Not(watch_flag),
                     selector_present],
                    branch == STATUS_MISS)
    c.prove_implies("status --watch rejects a selector as usage",
                    [arg == v("status"), watch_flag, selector_present],
                    branch == STATUS_USAGE)
    c.prove_implies("help trailing words report usage",
                    [arg == v("help"), tail != v("")],
                    branch == HELP_USAGE)


def main() -> int:
    c = Checker()
    check_start_gate(c)
    check_maintenance_gate(c)
    check_reply_mapping(c)
    check_branch_reachability(c)
    return c.finish("sync CLI coverage matrix")


if __name__ == "__main__":
    sys.exit(main())
