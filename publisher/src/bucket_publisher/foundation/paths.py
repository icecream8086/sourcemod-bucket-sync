"""Shared, backend-neutral runtime paths (frozen exe, wheel, source checkout).

Why this exists: PyInstaller, a wheel and a source run disagree about where
resources and writable data live. Every caller must get the same answer from
one module, without UI code importing ``infrastructure`` or hard-coding
``Path(__file__).parents[2]``.

External wheels doing the platform work:

* ``platformdirs`` chooses the per-user data directory (``%LOCALAPPDATA%`` on
  Windows, XDG on Linux/macOS) instead of hand-rolled environment guessing;
* ``importlib.resources`` finds package data in a source tree, an installed
  wheel and a PyInstaller ``_MEIPASS`` extraction without ``sys._MEIPASS``
  checks in UI code.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Iterator

#: Keep the historical on-Windows layout: ``%LOCALAPPDATA%\BucketSync\Publisher``.
_APP_NAME = "Publisher"
_APP_AUTHOR = "BucketSync"
_DATA_OVERRIDE = "BSP_DATA_DIR"
_RESOURCE_OVERRIDE = "BSP_RESOURCE_DIR"
_SCRATCH_OVERRIDE = "BSP_SCRATCH_DIR"


def is_frozen() -> bool:
    """True for a PyInstaller onefile/onedir process."""
    return bool(getattr(sys, "frozen", False))


def executable_dir() -> Path:
    """Directory holding the exe (frozen) or the ``publisher/`` checkout."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    root = _find_checkout()
    return root if root is not None else Path.cwd()


def _find_checkout() -> Path | None:
    here = Path(__file__).resolve()
    for candidate in here.parents:
        if (candidate / "pyproject.toml").is_file() and (candidate / "src").is_dir():
            return candidate
    return None


def is_source_checkout() -> bool:
    """True for the developer checkout (``.local`` data dir), not a wheel/frozen."""
    return _find_checkout() is not None


def project_root() -> Path:
    """Nearest source checkout root, or CWD when running from an installed wheel."""
    return _find_checkout() or Path.cwd()


def data_dir() -> Path:
    """Writable per-user data dir; ``BSP_DATA_DIR`` wins for tests/portable runs.

    Source checkout keeps ``publisher/.local``; a wheel/frozen install uses the
    platform data dir. Never writes next to installed package files.
    """
    override = os.environ.get(_DATA_OVERRIDE)
    if override:
        return Path(override).expanduser().resolve()
    if not is_frozen() and is_source_checkout():
        return project_root() / ".local"
    import platformdirs  # local import: installed/frozen path only needs it

    return Path(platformdirs.user_data_dir(_APP_NAME, _APP_AUTHOR, roaming=False))


def ensure_data_dir() -> Path:
    path = data_dir()
    path.mkdir(parents=True, exist_ok=True)
    return path


def resource_root() -> Path:
    """Bundled read-only resources (locales, QSS, geo) in every install shape."""
    override = os.environ.get(_RESOURCE_OVERRIDE)
    if override:
        return Path(override).expanduser().resolve()
    return Path(str(resources.files("bucket_publisher"))) / "resources"


def resource_path(*parts: str) -> Path:
    return resource_root().joinpath(*parts)


def locales_dir() -> Path:
    return resource_path("locales")


def qss_template_path() -> Path:
    return resource_path("style.qss.tmpl")


def scratch_dir() -> Path:
    """Writable scratch workspace; avoids a possibly locked ``%TEMP%``.

    ``BSP_SCRATCH_DIR`` makes CI/screenshot runs deterministic and lets the
    caller clean one directory instead of relying on the OS temp sweeper.
    """
    override = os.environ.get(_SCRATCH_OVERRIDE)
    base = Path(override).expanduser().resolve() if override else data_dir() / "tmp"
    base.mkdir(parents=True, exist_ok=True)
    return base


@contextmanager
def scratch_dir_for(prefix: str) -> Iterator[Path]:
    """Create a unique scratch directory and always remove it."""
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=scratch_dir()))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


def is_unc(path: Path | str) -> bool:
    """``\\\\server\\share`` paths are rejected for a workspace (SQLite/WAL)."""
    text = str(path)
    return text.startswith("\\\\") or text.startswith("//")


__all__ = [
    "data_dir",
    "ensure_data_dir",
    "executable_dir",
    "is_frozen",
    "is_source_checkout",
    "is_unc",
    "locales_dir",
    "project_root",
    "qss_template_path",
    "resource_path",
    "resource_root",
    "scratch_dir",
    "scratch_dir_for",
]
