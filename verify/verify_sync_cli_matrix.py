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


# HandleSync sub-branches
(HELP, CANCEL, CLEAN_ALL, CLEAN_KEY, PRUNE_ALL, PRUNE_KEY,
 MAP_USAGE, MAP_START, WATCH_STOP, WATCH_STATUS, WATCH_USAGE,
 RESET_OK, RESET_REFUSED, RELOAD, FORCE, STATUS_ALL, STATUS_SINGLE,
 STATUS_MISS, START, UNKNOWN) = range(20)

BRANCH_NAMES = {
    HELP: "help",
    CANCEL: "cancel",
    CLEAN_ALL: "clean(all)",
    CLEAN_KEY: "clean(key)",
    PRUNE_ALL: "prune(all)",
    PRUNE_KEY: "prune(key)",
    MAP_USAGE: "map(usage)",
    MAP_START: "map(start)",
    WATCH_STOP: "watch(stop)",
    WATCH_STATUS: "watch(status)",
    WATCH_USAGE: "watch(usage)",
    RESET_OK: "resetconf(ok)",
    RESET_REFUSED: "resetconf(refused)",
    RELOAD: "reload",
    FORCE: "force",
    STATUS_ALL: "status(all)",
    STATUS_SINGLE: "status(single)",
    STATUS_MISS: "status(no-match)",
    START: "start",
    UNKNOWN: "unknown",
}


def impl_branch(arg, arg2, args, index_found):
    """Mirror the if-chain in HandleSync, including sub-branches."""
    stop = Or(arg2 == v("off"), arg2 == v("stop"),
              arg2 == v("status stop"), arg2 == v("status off"))
    return If(Or(arg == v("help"), arg == v("?")), HELP,
           If(Or(arg == v("cancel"), arg == v("stop")), CANCEL,
           If(Or(arg == v("clean"), arg == v("cleanup")),
              If(arg2 == v(""), CLEAN_ALL, CLEAN_KEY),
           If(arg == v("prune"),
              If(arg2 == v(""), PRUNE_ALL, PRUNE_KEY),
           If(arg == v("map"),
              If(arg2 == v(""), MAP_USAGE, MAP_START),
           If(arg == v("watch"),
              If(stop, WATCH_STOP,
                 If(arg2 == v("status"), WATCH_STATUS, WATCH_USAGE)),
           If(arg == v("resetconf"),
              If(And(args == 6, arg2 == v("yes do as i say")),
                 RESET_OK, RESET_REFUSED),
           If(arg == v("reload"), RELOAD,
           If(arg == v("force"), FORCE,
           If(arg == v("status"),
              If(arg2 == v(""), STATUS_ALL,
                 If(index_found, STATUS_SINGLE, STATUS_MISS)),
           If(arg == v(""), START,
              UNKNOWN)))))))))))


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
    arg2 = String("branch_arg2")
    args = Int("branch_args")
    index_found = Bool("branch_index_found")
    branch = impl_branch(arg, arg2, args, index_found)

    witnesses = [
        (HELP, [args == 1, arg == v("help"), arg2 == v("")]),
        (CANCEL, [args == 1, arg == v("cancel"), arg2 == v("")]),
        (CLEAN_ALL, [args == 1, arg == v("clean"), arg2 == v("")]),
        (CLEAN_KEY, [args == 2, arg == v("clean"), arg2 == v("a.vpk")]),
        (PRUNE_ALL, [args == 1, arg == v("prune"), arg2 == v("")]),
        (PRUNE_KEY, [args == 2, arg == v("prune"), arg2 == v("a.vpk")]),
        (MAP_USAGE, [args == 1, arg == v("map"), arg2 == v("")]),
        (MAP_START, [args == 2, arg == v("map"), arg2 == v("a.vpk")]),
        (WATCH_STOP, [args == 2, arg == v("watch"), arg2 == v("stop")]),
        (WATCH_STATUS, [args == 2, arg == v("watch"), arg2 == v("status")]),
        (WATCH_USAGE, [args == 2, arg == v("watch"), arg2 == v("bogus")]),
        (RESET_OK, [args == 6, arg == v("resetconf"),
                    arg2 == v("yes do as i say")]),
        (RESET_REFUSED, [args == 5, arg == v("resetconf"),
                         arg2 == v("yes do as i say")]),
        (RELOAD, [args == 1, arg == v("reload"), arg2 == v("")]),
        (FORCE, [args == 1, arg == v("force"), arg2 == v("")]),
        (STATUS_ALL, [args == 1, arg == v("status"), arg2 == v("")]),
        (STATUS_SINGLE, [args == 2, arg == v("status"), arg2 == v("a.vpk"),
                         index_found]),
        (STATUS_MISS, [args == 2, arg == v("status"), arg2 == v("missing"),
                       Not(index_found)]),
        (START, [args == 0, arg == v(""), arg2 == v("")]),
        (UNKNOWN, [args == 1, arg == v("bogus"), arg2 == v("")]),
    ]
    for value, constraints in witnesses:
        c.reachable(f"branch reachable: {BRANCH_NAMES[value]}",
                    [branch == value, *constraints])

    # Guard behaviour that is easy to regress.
    c.prove_implies("map without key is usage, not start",
                    [arg == v("map"), arg2 == v("")],
                    branch == MAP_USAGE)
    c.prove_implies("watch invalid arg is usage, not status",
                    [arg == v("watch"), arg2 == v("bogus")],
                    branch == WATCH_USAGE)
    c.prove_implies("resetconf incomplete is refused",
                    [arg == v("resetconf"), args == 5],
                    branch == RESET_REFUSED)
    c.prove_implies("status missing key reports no match",
                    [arg == v("status"), arg2 != v(""), Not(index_found)],
                    branch == STATUS_MISS)


def main() -> int:
    c = Checker()
    check_start_gate(c)
    check_maintenance_gate(c)
    check_reply_mapping(c)
    check_branch_reachability(c)
    return c.finish("sync CLI coverage matrix")


if __name__ == "__main__":
    sys.exit(main())
