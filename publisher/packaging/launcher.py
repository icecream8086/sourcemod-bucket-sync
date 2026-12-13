"""PyInstaller entry point (no relative imports from a frozen script)."""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

from bucket_publisher.app import main


def _crash_file() -> Path:
    base = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path.cwd()
    return base / "startup-crash.log"


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except BaseException:
        try:
            _crash_file().write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        raise
