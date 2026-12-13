"""Dogfood tests: gui-recon must pass its own checks."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from gui_recon.checks import run_all
from gui_recon.collector import PythonImportCollector

TOOLS_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_CODES_NEVER = {
    "FSM_UNREACHABLE_STATE",
    "FSM_TRANSITION_UNREACHABLE",
    "FSM_DEAD_END",
    "FSM_NONDETERMINISTIC",
    "FSM_UNKNOWN_STATE",
    "FSM_BAD_INITIAL",
    "FSM_MISSING_ACTION",
    "LINK_UNREACHABLE",
    "LINK_UNKNOWN_FSM",
    "LINK_UNKNOWN_EVENT",
    "NAME_DUPLICATE",
    "NAME_UNKNOWN_REF",
    "REUSE_OVERLAP",
    "REUSE_DUPLICATE",
}


def _selfcheck_registry():
    return PythonImportCollector(["gui_recon.selfcheck"]).collect()


def test_selfcheck_collects_components_actions_fsms() -> None:
    registry = _selfcheck_registry()
    assert {"collector", "checks.fsm", "checks.crud", "report", "cli"} <= set(
        registry.components
    )
    assert all(
        component.kind == "service" for component in registry.components.values()
    )
    assert {
        "collector.collect",
        "checks.fsm.check",
        "checks.fsm.link",
        "checks.crud.check",
        "report.json",
        "cli.main",
    } <= set(registry.actions)
    assert set(registry.fsms) == {"recon_run", "reporting"}
    assert len(registry.links) == 1
    assert registry.entities == {}, "selfcheck must not fake entities for CRUD"
    assert len(registry.capabilities) >= 2


def test_selfcheck_has_zero_errors_and_expected_codes_absent() -> None:
    registry = _selfcheck_registry()
    issues = run_all(registry)
    errors = [issue for issue in issues if issue.severity.value == "error"]
    assert errors == [], [f"{issue.code} {issue.subject}" for issue in errors]
    assert not {issue.code for issue in issues} & EXPECTED_CODES_NEVER


def test_selfcheck_links_are_reachable() -> None:
    registry = _selfcheck_registry()
    links = registry.links
    assert [(link.src, link.dst) for link in links] == [
        ("recon_run.checked", "reporting.write")
    ]
    issues = run_all(registry)
    assert "LINK_UNREACHABLE" not in {issue.code for issue in issues}


def test_selfcheck_cli_subprocess_exits_zero() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "gui_recon",
            "check",
            "--module",
            "gui_recon.selfcheck",
        ],
        cwd=TOOLS_ROOT,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    assert "summary: 0 errors" in result.stdout
    combined = result.stdout + result.stderr
    assert "error" not in result.stdout.split("summary:")[0].lower(), combined
