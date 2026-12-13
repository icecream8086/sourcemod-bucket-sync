"""Command line interface: ``gui-recon check [...]``."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from .checks import CheckContext, run_all
from .collector import PythonImportCollector, Registry
from .config import FAIL_ON_VALUES, Config, ConfigError, load_config
from .report import Report, __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gui-recon",
        description=(
            "Annotation-driven functional reconciliation. "
            "Works for GUI views, service modules, and plain libraries."
        ),
    )
    parser.add_argument(
        "--version", action="version", version=f"gui-recon {__version__}"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    check = subparsers.add_parser(
        "check", help="collect @entity/@crud/@component/@action/@fsm/@link and prove them"
    )
    check.add_argument(
        "--config",
        type=Path,
        help="recon.toml with [recon] modules/fail_on/z3_timeout_ms/naming/ignore",
    )
    check.add_argument(
        "--module",
        action="append",
        default=None,
        metavar="MODULE",
        help="importable module to collect; repeatable; overrides [recon].modules",
    )
    check.add_argument(
        "--json", dest="json_path", type=Path, metavar="PATH", help="write a JSON report"
    )
    check.add_argument(
        "--fail-on",
        choices=FAIL_ON_VALUES,
        default=None,
        help="exit 1 when this severity or worse occurs (default: error)",
    )
    check.add_argument(
        "--z3-timeout-ms",
        type=int,
        default=None,
        metavar="MS",
        help="Z3 query timeout (default: 5000)",
    )
    check.add_argument(
        "--ignore-code",
        action="append",
        default=[],
        metavar="CODE",
        help="hide/fail-open on an issue code; repeatable; adds to [recon.ignore].codes",
    )
    check.add_argument(
        "--list-annotations",
        action="store_true",
        help="print the collected entities/components/FSMs/actions first",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "check":
        return _cmd_check(args, parser)
    parser.error(f"unknown command {args.command!r}")  # pragma: no cover
    return 2


def _cmd_check(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    config = Config()
    if args.config is not None:
        try:
            config = load_config(args.config)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2

    modules = tuple(args.module) if args.module else config.modules
    if not modules:
        print(
            "error: no modules to collect; pass --module or set [recon].modules in recon.toml",
            file=sys.stderr,
        )
        return 2

    fail_on = args.fail_on or config.fail_on
    if fail_on not in FAIL_ON_VALUES:
        print(f"error: invalid fail_on {fail_on!r}", file=sys.stderr)
        return 2

    timeout_ms = (
        args.z3_timeout_ms if args.z3_timeout_ms is not None else config.z3_timeout_ms
    )
    if timeout_ms <= 0:
        print("error: --z3-timeout-ms must be positive", file=sys.stderr)
        return 2

    try:
        registry = PythonImportCollector(modules).collect()
    except Exception as exc:  # noqa: BLE001 - user modules can fail in any way
        print(f"error: cannot collect {', '.join(modules)}: {exc}", file=sys.stderr)
        return 2

    if args.list_annotations:
        print(format_registry(registry))

    context = CheckContext(
        action_pattern=config.action_pattern,
        z3_timeout_ms=timeout_ms,
    )
    report = Report(issues=run_all(registry, context))
    ignored = set(config.ignore_codes) | set(args.ignore_code or [])
    report = report.filtered(ignored)

    print(report.render_text())

    if args.json_path is not None:
        try:
            target = report.write_json(args.json_path)
        except OSError as exc:
            print(f"error: cannot write JSON report: {exc}", file=sys.stderr)
            return 2
        print(f"json report: {target}")

    return report.exit_code(fail_on)


def format_registry(registry: Registry) -> str:
    lines: list[str] = []
    lines.append(f"modules ({len(registry.modules)}): {', '.join(registry.modules) or '-'}")
    lines.append(
        "entities ({count}): {names}".format(
            count=len(registry.entities),
            names=", ".join(sorted(registry.entities)) or "-",
        )
    )
    components = [
        f"{name} [{component.kind}]"
        for name, component in sorted(registry.components.items())
    ]
    lines.append(
        f"components ({len(registry.components)}): " + (", ".join(components) or "-")
    )
    fsms = [
        f"{name}(initial={fsm.initial}, states={len(fsm.state_set)})"
        for name, fsm in sorted(registry.fsms.items())
    ]
    lines.append(f"fsms ({len(registry.fsms)}): " + (", ".join(fsms) or "-"))
    lines.append(
        "actions ({count}): {names}".format(
            count=len(registry.actions),
            names=", ".join(sorted(registry.actions)) or "-",
        )
    )
    links = [f"{link.src} -> {link.dst}" for link in registry.links]
    lines.append(f"links ({len(registry.links)}): " + (", ".join(links) or "-"))
    capabilities = [
        f"{name}[{', '.join(capability.provides)}]"
        for name, capability in sorted(registry.capabilities.items())
    ]
    lines.append(
        f"capabilities ({len(registry.capabilities)}): "
        + (", ".join(capabilities) or "-")
    )
    return "\n".join(lines)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
