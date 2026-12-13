"""Capture the M0 shell screenshots at 1440x900.

Runs on the offscreen platform so it works headless and never steals focus:

    .venv\\Scripts\\python.exe scripts\\capture_shell.py

Writes ``publisher/docs/images/m0-shell.png`` (Default) and
``m0-shell-dark.png`` (Dark). Exit code 0 only when both are 1440x900.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

# Must be set before Qt is imported: headless, and 1:1 pixels for the docs.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
# The offscreen plugin ships no fonts; point it at the Windows font directory so
# the screenshot shows real text instead of tofu boxes.
if not os.environ.get("QT_QPA_FONTDIR"):
    _fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if _fonts.is_dir():
        os.environ["QT_QPA_FONTDIR"] = str(_fonts)

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:  # allow running from a checkout without installation
    sys.path.insert(0, str(SRC))

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402

from bucket_publisher.app import create_application, create_window  # noqa: E402
from bucket_publisher.constants import (  # noqa: E402
    WINDOW_DEFAULT_HEIGHT,
    WINDOW_DEFAULT_WIDTH,
)

IMAGES_DIR = ROOT / "docs" / "images"

SHOTS: tuple[tuple[str, str, str], ...] = (
    ("default", "zh-CN", "m0-shell.png"),
    ("dark", "zh-CN", "m0-shell-dark.png"),
)


def _ephemeral_settings() -> QSettings:
    """Throw-away settings file: the script must not read/write the user profile."""
    path = Path(tempfile.mkdtemp(prefix="bsp-capture-")) / "ui.ini"
    return QSettings(str(path), QSettings.Format.IniFormat)


def _capture(theme: str, language: str, filename: str) -> Path:
    from PySide6.QtWidgets import QApplication

    app = create_application()
    window = create_window(language=language, theme=theme, settings=_ephemeral_settings())
    window.resize(WINDOW_DEFAULT_WIDTH, WINDOW_DEFAULT_HEIGHT)
    window.show()
    for _ in range(8):
        app.processEvents()
    window.shell.apply_breakpoint(window.width())
    app.processEvents()

    pixmap = window.grab()
    target = IMAGES_DIR / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    if not pixmap.save(str(target), "PNG"):
        raise RuntimeError(f"could not write {target}")

    window.close()
    QApplication.processEvents()
    return target


def main() -> int:
    IMAGES_DIR.mkdir(parents=True, exist_ok=True)
    problems: list[str] = []
    for theme, language, filename in SHOTS:
        target = _capture(theme, language, filename)
        image = QImage(str(target))
        size = (image.width(), image.height())
        print(f"{filename}: {size[0]}x{size[1]}  theme={theme}  lang={language}  -> {target}")
        if size != (WINDOW_DEFAULT_WIDTH, WINDOW_DEFAULT_HEIGHT):
            problems.append(f"{filename} is {size[0]}x{size[1]}, expected 1440x900")
    if problems:
        for problem in problems:
            print(f"ERROR: {problem}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
