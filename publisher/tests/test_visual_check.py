"""The headless visual harness itself is part of the contract.

A single-page run is cheap (~3 s) and proves the offscreen composition root
boots, seeds a workspace, captures a real 1440x900 frame and reports no
stylesheet/i18n failures. Full 5x3 matrices run from the CLI, not from pytest.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def test_visual_harness_captures_a_real_frame(tmp_path: Path) -> None:
    env = os.environ.copy()
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["QT_QPA_FONTDIR"] = str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts")
    completed = subprocess.run(
        [
            sys.executable,
            "scripts/visual_check.py",
            "--themes",
            "default",
            "--pages",
            "overview",
            "--out",
            str(tmp_path),
        ],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    image = tmp_path / "default-overview.png"
    assert image.is_file() and image.stat().st_size > 10_000
    report = json.loads((tmp_path / "visual-report.json").read_text(encoding="utf-8"))
    assert report["failures"] == []
    capture = report["captures"][0]
    assert capture["size"] == [1440, 900]
    assert capture["colours"] > 50
