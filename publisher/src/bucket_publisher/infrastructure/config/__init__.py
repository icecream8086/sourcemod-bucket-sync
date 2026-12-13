"""TOML configuration adapters (``config.toml`` + ``ui.toml``).

Both files live in ``data_dir`` and are written atomically; neither is a
database table (ADR-019).  :mod:`atomic` is shared with the sync-map gateway and
can be reused by the plugin state store.
"""

from __future__ import annotations

from .atomic import FileLock, atomic_write_bytes
from .toml_config import (
    CONFIG_INVALID_CODE,
    TomlConfigStore,
    apply_config,
    dump_toml,
    load_toml_document,
    parse_config,
)
from .ui_settings import TomlUiSettings, apply_ui, parse_ui

__all__ = [
    "CONFIG_INVALID_CODE",
    "FileLock",
    "TomlConfigStore",
    "TomlUiSettings",
    "apply_config",
    "apply_ui",
    "atomic_write_bytes",
    "dump_toml",
    "load_toml_document",
    "parse_config",
    "parse_ui",
]
