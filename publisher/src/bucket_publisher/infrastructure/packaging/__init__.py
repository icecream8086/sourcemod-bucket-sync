"""Path resolution for both a frozen one-file exe and a source checkout.

Every path used at runtime is computed here; nothing else may build paths from
``Path(__file__)`` (ARCHITECTURE section 9, "path rules").
"""

from __future__ import annotations

from .paths import (
    data_dir,
    ensure_data_dir,
    env_path,
    exe_dir,
    is_frozen,
    locales_dir,
    plugins_dir,
    project_root,
    qss_template_path,
    resource_root,
)

__all__ = [
    "data_dir",
    "ensure_data_dir",
    "env_path",
    "exe_dir",
    "is_frozen",
    "locales_dir",
    "plugins_dir",
    "project_root",
    "qss_template_path",
    "resource_root",
]
