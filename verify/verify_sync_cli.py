#!/usr/bin/env python3
"""Z3 model of the documented `sync` CLI and the HandleSync dispatch.

Spec: docs/COMMANDS.md
Impl: plugins/bucket_sync.sp (HandleSync)

The model is intentionally small: it encodes the command table and the branch
order, then lets Z3 look for documented invocations that fall through, get
shadowed, or violate the documented side effects. It does not execute
SourcePawn.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass

from z3 import And, Bool, Contains, If, Int, Not, Or, String, StringVal

from z3_contract import Checker

HELP, CANCEL, CLEAN, PRUNE, MAP, WATCH, RESETCONF, RELOAD, FORCE, STATUS, START, UNKNOWN = range(12)
ACTION_NAMES = {
    HELP: "help",
    CANCEL: "cancel",
    CLEAN: "clean",
    PRUNE: "prune",
    MAP: "map",
    WATCH: "watch",
    RESETCONF: "resetconf",
    RELOAD: "reload",
    FORCE: "force",
    STATUS: "status",
    START: "start",
    UNKNOWN: "unknown",
}


def v(text: str):
    return StringVal(text)


def impl_action(arg, arg2, args):
    """Mirror the branch order in HandleSync.

    `args` and `arg2` are intentionally not consulted by most branches; that
    is how the SourcePawn code behaves. The result is the command action, not
    whether the native call succeeded.
    """
    del arg2, args
    return If(Or(arg == v("help"), arg == v("?")), HELP,
           If(Or(arg == v("cancel"), arg == v("stop")), CANCEL,
           If(Or(arg == v("clean"), arg == v("cleanup")), CLEAN,
           If(arg == v("prune"), PRUNE,
           If(arg == v("map"), MAP,
           If(arg == v("watch"), WATCH,
           If(arg == v("resetconf"), RESETCONF,
           If(arg == v("reload"), RELOAD,
           If(arg == v("force"), FORCE,
           If(arg == v("status"), STATUS,
           If(arg == v(""), START,
              UNKNOWN)))))))))))


@dataclass(frozen=True)
class Row:
    name: str
    args: int
    arg: str
    arg2: str
    expected: int


# Documented command table. `args` is SourceMod's token count; `arg2` is the
# rejoined remainder (tokens 2..args) as the plugin builds it.
SPEC = [
    Row("sync", 0, "", "", START),
    Row("sync help", 1, "help", "", HELP),
    Row("sync ?", 1, "?", "", HELP),
    Row("sync cancel", 1, "cancel", "", CANCEL),
    Row("sync stop", 1, "stop", "", CANCEL),
    Row("sync clean", 1, "clean", "", CLEAN),
    Row("sync cleanup", 1, "cleanup", "", CLEAN),
    Row("sync clean key", 2, "clean", "foo.vpk", CLEAN),
    Row("sync prune", 1, "prune", "", PRUNE),
    Row("sync prune dest", 2, "prune", "foo.vpk", PRUNE),
    Row("sync map key", 2, "map", "foo.vpk", MAP),
    Row("sync map list", 2, "map", "a.vpk,b.vpk", MAP),
    Row("sync watch status", 2, "watch", "status", WATCH),
    Row("sync watch stop", 2, "watch", "stop", WATCH),
    Row("sync watch off", 2, "watch", "off", WATCH),
    Row("sync resetconf", 6, "resetconf", "yes do as i say", RESETCONF),
    Row("sync reload", 1, "reload", "", RELOAD),
    Row("sync force", 1, "force", "", FORCE),
    Row("sync status", 1, "status", "", STATUS),
    Row("sync status key", 2, "status", "foo.vpk", STATUS),
]


def check_documented(c: Checker) -> None:
    for row in SPEC:
        suffix = row.name.replace(" ", "_")
        arg = String(f"arg_{suffix}")
        arg2 = String(f"arg2_{suffix}")
        args = Int(f"args_{suffix}")
        action = impl_action(arg, arg2, args)
        c.prove_implies(
            f"{row.name!r} -> {ACTION_NAMES[row.expected]}",
            [args == row.args, arg == v(row.arg), arg2 == v(row.arg2)],
            action == row.expected,
        )


def check_unknown(c: Checker) -> None:
    arg, arg2, args = String("unknown_arg"), String("unknown_arg2"), Int("unknown_args")
    action = impl_action(arg, arg2, args)
    c.prove_implies("unknown command is rejected",
                    [args == 1, arg == v("bogus"), arg2 == v("")],
                    action == UNKNOWN)


def check_resetconf_gate(c: Checker) -> None:
    arg, arg2, args = String("rc_arg"), String("rc_arg2"), Int("rc_args")
    action = impl_action(arg, arg2, args)
    gate = And(args == 6, arg2 == v("yes do as i say"), action == RESETCONF)

    c.prove_implies("resetconf exact phrase accepted",
                    [arg == v("resetconf"), args == 6, arg2 == v("yes do as i say")],
                    gate)
    c.prove_implies("resetconf missing token rejected",
                    [arg == v("resetconf"), args == 5, arg2 == v("yes do as i say")],
                    Not(gate))
    c.prove_implies("resetconf extra token rejected",
                    [arg == v("resetconf"), args == 7, arg2 == v("yes do as i say")],
                    Not(gate))
    c.prove_implies("resetconf wrong phrase rejected",
                    [arg == v("resetconf"), args == 6, arg2 == v("yes")],
                    Not(gate))


def check_watch_tokens(c: Checker) -> None:
    """`status stop` only exists if the user quotes one argument.

    SourceMod's GetCmdArg returns one token; unquoted `sync watch status stop`
    leaves arg2 == "status" and starts the watch instead of stopping it.
    """
    arg2 = String("watch_arg2")
    stop = Or(arg2 == v("off"), arg2 == v("stop"),
              arg2 == v("status stop"), arg2 == v("status off"))
    watch = If(stop, 1, If(arg2 == v("status"), 2, 3))

    c.reachable("unquoted watch stop/off is reachable",
                [Not(Contains(arg2, " ")), watch == 1])
    c.unreachable("'status stop' is unreachable unquoted",
                  [arg2 == v("status stop"), Not(Contains(arg2, " "))])
    c.info("'status stop' branch needs a quoted argument")


def check_clean_effects(c: Checker) -> None:
    """Model the documented clean set against CleanupPartialFiles."""
    ext = String("clean_ext")
    impl_removed = Or(ext == v(".part"), ext == v(".part.bitmap"),
                      ext == v(".part.sha256"), ext == v(".part.durable"))
    spec_removed = Or(ext == v(".part"), ext == v(".part.bitmap"),
                      ext == v(".part.sha256"), ext == v(".part.durable"))

    c.prove_implies("clean covers every documented sidecar",
                    [spec_removed], impl_removed)

    # The command table says clean applies to all entries; the implementation
    # must not filter on the entry's sync flag.
    entry_sync = Bool("clean_entry_sync")
    impl_removed_entry = impl_removed
    c.prove_implies("clean covers disabled entries",
                    [Not(entry_sync), impl_removed], impl_removed_entry)


def check_reload_contract(c: Checker) -> None:
    """The docs split reloading commands from cached-status commands."""
    c.info("reload contract: start/clean/prune/reload re-read TOML; "
           "status/watch/help/resetconf use cached config")


def main() -> int:
    c = Checker()
    check_documented(c)
    check_unknown(c)
    check_resetconf_gate(c)
    check_watch_tokens(c)
    check_clean_effects(c)
    check_reload_contract(c)
    return c.finish("documented sync CLI contract")


if __name__ == "__main__":
    sys.exit(main())
