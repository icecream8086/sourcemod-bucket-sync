"""The annotation contract is executable.

Two things are checked here:

1. ``bucket_publisher.recon_spec`` really decorates the shipped classes and the
   tool still finds no issues against them (exit code 0 + expected collectors);
2. the CRUD checker is not vacuous: a deliberately incomplete registry produces
   ``CRUD_MISSING_OP``. That is the "annotations must be useful" half: if the
   tool cannot fail, a green run means nothing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
TOOLS = REPO / "tools"

for path in (str(SRC), str(TOOLS)):
    if path not in sys.path:
        sys.path.insert(0, path)

from gui_recon.checks import CheckContext, check_crud  # noqa: E402
from gui_recon.collector import PythonImportCollector, Registry  # noqa: E402
from gui_recon.model import Crud, Entity  # noqa: E402


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        [str(SRC), str(TOOLS)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    return env


def test_recon_spec_is_clean(tmp_path: Path) -> None:
    report = tmp_path / "recon.json"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "gui_recon",
            "check",
            "--config",
            "recon.toml",
            "--json",
            str(report),
            "--fail-on",
            "warning",
        ],
        cwd=str(REPO),
        env=_env(),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["summary"]["error"] == 0
    assert payload["summary"]["warning"] == 0


def test_recon_collects_the_real_surfaces() -> None:
    registry = PythonImportCollector(("bucket_publisher.recon_spec",)).collect()
    assert set(registry.entities) == {"BucketProfile", "MapEntry"}
    assert set(registry.components) == {
        "buckets",
        "catalog",
        "entries",
        "entry-ledger",
        "overview",
        "settings",
        "upload",
    }
    assert len(registry.actions) >= 26
    assert {"entries.import", "entries.export", "buckets.activate"} <= set(
        registry.actions
    )
    assert {"upload.plan", "upload.start", "upload.cancel"} <= set(registry.actions)
    assert {"overview.refresh", "settings.load", "settings.export"} <= set(
        registry.actions
    )
    assert {"upload.pause", "upload.resume", "upload.cancel_job"} <= set(registry.actions)
    assert "settings.clear_workspace" in registry.actions
    assert set(registry.capabilities) == {
        "entry-ledger",
        "profile-admin",
        "sync-map-io",
        "upload-control",
        "workspace-reset",
    }
    assert set(registry.fsms) == {"entry_status", "upload_job"}
    assert registry.fsms["entry_status"].initial == "draft"
    assert len(registry.fsms["entry_status"].transitions) == 18
    assert registry.fsms["upload_job"].initial == "planned"
    assert len(registry.fsms["upload_job"].transitions) == 11
    assert len(registry.links) == 1
    # Every CRUD op for both entities is really decorated.
    pairs = {(spec.entity, spec.op) for spec in registry.cruds}
    assert pairs == {
        (entity, op)
        for entity in ("BucketProfile", "MapEntry")
        for op in ("C", "R", "U", "D")
    }


def test_recon_spec_is_not_imported_by_the_app() -> None:
    # A fresh interpreter: the collector tests above import recon_spec here.
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys, bucket_publisher.app; "
                "print('bucket_publisher.recon_spec' in sys.modules)"
            ),
        ],
        cwd=str(REPO),
        env=_env(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "False"


def test_crud_checker_fails_a_missing_handler() -> None:
    registry = Registry()
    registry.entities["Order"] = Entity(name="Order", table="orders")
    registry.cruds = [
        Crud(entity="Order", op="C", handler="orders.create"),
        Crud(entity="Order", op="R", handler="orders.get"),
        Crud(entity="Order", op="U", handler="orders.update"),
    ]
    issues = check_crud(registry, CheckContext())
    codes = {issue.code for issue in issues}
    assert "CRUD_MISSING_OP" in codes
    missing = [issue for issue in issues if issue.code == "CRUD_MISSING_OP"]
    assert missing and "Order" in missing[0].subject
