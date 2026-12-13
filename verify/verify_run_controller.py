#!/usr/bin/env python3
"""Z3 model of RunController and the StartFiltered gate order.

Impl:
  src/extension/run_controller.cpp  RunController::Start / BeginMaintenance /
                                    Cancel / OnPlayerJoined / Finish
  src/extension/extension.cpp                 BucketSyncExtension::StartFiltered

The point of this contract check is the *order* of the two gates in
StartFiltered and the forced/player-join exemptions:

  StartFiltered(force, filters):
      if (!force && !players_.IsEmpty()) return 0;   // player gate first
      if (!worker_pool_) return -1;
      return run_controller_.Start(...);             // 2 = busy, -1 = submit failed

  RunController::Start: state_ != Idle -> 2; submit failure -> state back to
  Idle, forced cleared, progress Failed, return -1.

  OnPlayerJoined: only a Running controller reacts; forced runs continue,
  normal runs are cancelled.

TLA+ covers the state machine/interleavings (`BucketSyncRunController.tla`);
this file pins the return-code table and the gate order so a refactor cannot
silently swap them again.
"""
from __future__ import annotations

import sys

from z3 import And, Bool, If, Int, Not, Or

from z3_contract import Checker

# extension.cpp RunState / RunController::State
IDLE, RUNNING, CANCELLING, MAINTENANCE = range(4)

# BucketSync_Start / StartKey result codes
REFUSED, STARTED, ALREADY, FAILED = 0, 1, 2, -1

# RunController::PlayerJoin
IGNORED, CONTINUE_FORCED, CANCEL = range(3)


def start_filtered(state, force, players, worker, submit_ok):
    """Mirror BucketSyncExtension::StartFiltered -> RunController::Start."""
    return If(And(Not(force), players), REFUSED,
              If(state != IDLE, ALREADY,
                 If(Not(worker), FAILED,
                    If(submit_ok, STARTED, FAILED))))


def on_player_joined(state, forced):
    """Mirror RunController::OnPlayerJoined."""
    return If(state != RUNNING, IGNORED,
              If(forced, CONTINUE_FORCED, CANCEL))


def cancel_accepted(state):
    """Mirror RunController::Cancel: only Running/Cancelling react."""
    return Or(state == RUNNING, state == CANCELLING)


def begin_maintenance(state, worker, submit_ok):
    """Mirror RunController::BeginMaintenance: Idle + a worker only."""
    return If(And(state == IDLE, worker, submit_ok), STARTED, FAILED)


def finish_state(_state):
    """RunController::Finish always lands in Idle (called by both job kinds)."""
    return IDLE


def check_start_gate(c: Checker) -> None:
    state, force, players, worker, submit = (
        Int("start_state"), Bool("start_force"), Bool("start_players"),
        Bool("start_worker"), Bool("start_submit"))
    result = start_filtered(state, force, players, worker, submit)

    c.prove_implies("player gate precedes the busy check",
                    [state == RUNNING, players, Not(force)],
                    result == REFUSED)
    c.unreachable("busy is not reported before the player gate",
                  [state == RUNNING, players, Not(force), result == ALREADY])
    c.prove_implies("busy is reported with no players",
                    [state == RUNNING, Not(players)], result == ALREADY)
    c.prove_implies("forced start skips the player gate but not the busy check",
                    [state == RUNNING, players, force], result == ALREADY)
    c.prove_implies("idle + players + !force refuses",
                    [state == IDLE, players, Not(force)], result == REFUSED)
    c.prove_implies("idle + players + force + worker + submit starts",
                    [state == IDLE, players, force, worker, submit],
                    result == STARTED)
    c.prove_implies("idle + no players + worker + submit starts",
                    [state == IDLE, Not(players), worker, submit],
                    result == STARTED)
    c.prove_implies("player gate precedes the worker check",
                    [state == IDLE, players, Not(force), Not(worker)],
                    result == REFUSED)
    c.prove_implies("missing worker reports -1",
                    [state == IDLE, Not(players), Not(worker)],
                    result == FAILED)
    c.prove_implies("failed submit reports -1",
                    [state == IDLE, Not(players), worker, Not(submit)],
                    result == FAILED)
    c.prove("start result is total",
            Or(result == STARTED, result == ALREADY,
               result == REFUSED, result == FAILED))


def check_join(c: Checker) -> None:
    state, forced = Int("join_state"), Bool("join_forced")
    joined = on_player_joined(state, forced)

    c.prove_implies("forced run keeps running on a player join",
                    [state == RUNNING, forced], joined == CONTINUE_FORCED)
    c.prove_implies("normal run is cancelled on a player join",
                    [state == RUNNING, Not(forced)], joined == CANCEL)
    c.prove_implies("non-running controller ignores the join",
                    [state != RUNNING], joined == IGNORED)
    c.prove_implies("forced is never cancelled by a join",
                    [forced], joined != CANCEL)
    c.prove("join result is total",
            Or(joined == IGNORED, joined == CONTINUE_FORCED, joined == CANCEL))


def check_maintenance(c: Checker) -> None:
    state, worker, submit = Int("maint_state"), Bool("maint_worker"), Bool("maint_submit")
    queued = begin_maintenance(state, worker, submit)

    c.prove_implies("idle + worker + submit queues maintenance",
                    [state == IDLE, worker, submit], queued == STARTED)
    c.prove_implies("running blocks maintenance",
                    [state == RUNNING], queued == FAILED)
    c.prove_implies("cancelling blocks maintenance",
                    [state == CANCELLING], queued == FAILED)
    c.prove_implies("maintenance in progress blocks another maintenance",
                    [state == MAINTENANCE], queued == FAILED)
    c.prove_implies("failed submit blocks maintenance",
                    [state == IDLE, worker, Not(submit)], queued == FAILED)
    c.prove_implies("no worker blocks maintenance",
                    [state == IDLE, Not(worker)], queued == FAILED)
    # The state machine claim: while Maintenance is entered under the lock,
    # Start cannot see Idle, so it reports busy.
    state2, force2, players2, worker2 = (
        Int("m_state"), Bool("m_force"), Bool("m_players"), Bool("m_worker"))
    c.prove_implies("start is refused while a maintenance job holds the state",
                    [state2 == MAINTENANCE, worker2, Not(players2)],
                    start_filtered(state2, force2, players2, worker2, True) == ALREADY)


def check_cancel(c: Checker) -> None:
    state = Int("cancel_state")
    accepted = cancel_accepted(state)

    c.prove_implies("cancel is accepted while running",
                    [state == RUNNING], accepted)
    c.prove_implies("cancel is accepted while cancelling",
                    [state == CANCELLING], accepted)
    c.prove_implies("cancel is ignored while idle",
                    [state == IDLE], Not(accepted))
    c.prove_implies("cancel is ignored during maintenance",
                    [state == MAINTENANCE], Not(accepted))


def check_finish(c: Checker) -> None:
    state = Int("finish_state")
    nxt = finish_state(state)

    c.prove("finish always lands in Idle", nxt == IDLE)
    c.prove_implies("after finish a new run can start",
                    [state != IDLE],
                    start_filtered(nxt, False, False, True, True) == STARTED)


def main() -> int:
    c = Checker()
    check_start_gate(c)
    check_join(c)
    check_maintenance(c)
    check_cancel(c)
    check_finish(c)
    c.info("state machine interleavings are covered by "
           "verify/tla/BucketSyncRunController.tla")
    return c.finish("run controller / start gate contract")


if __name__ == "__main__":
    sys.exit(main())
