"""Shared pytest setup: offscreen Qt platform and one ready-to-use main window."""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Must happen before any Qt object exists (pytest-qt creates QApplication lazily).
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.*=false")

import pytest  # noqa: E402
from PySide6.QtCore import QSettings  # noqa: E402

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture
def repo_root() -> Path:
    """``publisher/`` checkout root."""
    return Path(__file__).resolve().parents[1]


@pytest.fixture
def ui_settings(tmp_path: Path) -> QSettings:
    """Isolated QSettings so tests never touch (or read) the real user profile."""
    return QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat)


@pytest.fixture
def window(qtbot, ui_settings):
    """A shown MainWindow in the Default theme with zh-CN text."""
    from bucket_publisher.app import create_window

    win = create_window(theme="default", settings=ui_settings)
    qtbot.addWidget(win)
    win.show()
    qtbot.wait(20)
    yield win
    win.close()
