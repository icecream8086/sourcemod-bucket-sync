"""Infrastructure facade over :mod:`bucket_publisher.foundation.paths`.

The single implementation lives in the foundation module so UI code (QSS,
translator, world map) can resolve bundled resources without importing
``infrastructure``. This module keeps the historical API used by the
composition root, credentials source and plugin loader.
"""

from __future__ import annotations

from pathlib import Path

from ...foundation.paths import (
    data_dir,
    ensure_data_dir,
    executable_dir,
    is_frozen,
    is_unc,
    locales_dir,
    project_root,
    qss_template_path,
    resource_path,
    resource_root,
    scratch_dir,
    scratch_dir_for,
)


def exe_dir() -> Path:
    """Directory of the executable (frozen) or the publisher project root."""
    return executable_dir()


def workspace_path() -> Path:
    """Default workspace database (``data_dir/workspace.sqlite``)."""
    return data_dir() / "workspace.sqlite"


def config_path() -> Path:
    return data_dir() / "config.toml"


def ui_config_path() -> Path:
    return data_dir() / "ui.toml"


def logs_dir() -> Path:
    return data_dir() / "logs"


def log_path() -> Path:
    return logs_dir() / "publisher.log"


def plugins_state_dir() -> Path:
    """Host-owned plugin state/config root (``data_dir/plugins/``)."""
    return data_dir() / "plugins"


def diagnostics_dir() -> Path:
    return data_dir() / "diagnostics"


def env_path() -> Path:
    """Bundled ``.env``: exe side when frozen, project root otherwise."""
    return exe_dir() / ".env"


def plugins_dir() -> Path:
    """External plugin code root (``plugins-external`` for source runs)."""
    if is_frozen():
        return exe_dir() / "plugins"
    return project_root() / "plugins-external"


__all__ = [
    "config_path",
    "data_dir",
    "diagnostics_dir",
    "ensure_data_dir",
    "env_path",
    "exe_dir",
    "is_frozen",
    "is_unc",
    "locales_dir",
    "log_path",
    "logs_dir",
    "plugins_dir",
    "plugins_state_dir",
    "project_root",
    "qss_template_path",
    "resource_path",
    "resource_root",
    "scratch_dir",
    "scratch_dir_for",
    "ui_config_path",
    "workspace_path",
]
