"""``ui.toml`` adapter (``ports.settings.UiSettings``).

UI preferences are per-machine and per-user; they never enter the workspace
database (ADR-019).  The file uses the section layout of UI-LAYER section 12::

    [window] geometry/state
    [appearance] theme/motion
    [i18n] language
    [entries] column_widths
    [shell] rail_collapsed
    [onboarding] done

Writes are atomic (same-directory temp file -> fsync -> ``os.replace``) and
preserve unknown keys; a broken file returns defaults and is never overwritten.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping as MappingABC
from dataclasses import replace
from pathlib import Path
from typing import Any, Final

from ...constants import SETTINGS_KEY_LANGUAGE, SETTINGS_KEY_THEME
from ...domain.errors import StorageError
from ...ports.settings import UiPreferences
from .atomic import atomic_write_bytes
from .toml_config import (
    CONFIG_INVALID_CODE,
    _pick_optional_str,
    _pick_str,
    dump_toml,
    load_toml_document,
    section,
)

logger = logging.getLogger(__name__)

_THEME_DEFAULT: Final[str] = UiPreferences().theme
_MOTION_DEFAULT: Final[str] = UiPreferences().motion


def _pick_bool(
    document: MappingABC[str, Any], key: str, default: bool
) -> bool:
    value = document.get(key, default)
    return value if isinstance(value, bool) else default


def _column_widths(value: Any) -> dict[str, int]:
    """Accept both a ``[entries.column_widths]`` table and a TOML array."""
    if isinstance(value, MappingABC):
        widths: dict[str, int] = {}
        for key, width in value.items():
            if isinstance(width, int) and not isinstance(width, bool):
                widths[str(key)] = int(width)
        return widths
    if isinstance(value, (list, tuple)):
        return {
            str(index): int(width)
            for index, width in enumerate(value)
            if isinstance(width, int) and not isinstance(width, bool)
        }
    return {}


def parse_ui(document: MappingABC[str, Any]) -> UiPreferences:
    """Build an immutable :class:`UiPreferences` from a parsed ``ui.toml``."""
    defaults = UiPreferences()
    window = section(document, "window")
    appearance = section(document, "appearance")
    i18n = section(document, "i18n")
    entries = section(document, "entries")
    shell = section(document, "shell")
    onboarding = section(document, "onboarding")
    return UiPreferences(
        language=_pick_str(i18n, "language", defaults.language),
        theme=_pick_str(appearance, "theme", _THEME_DEFAULT),
        motion=_pick_str(appearance, "motion", _MOTION_DEFAULT),
        window_geometry=_pick_optional_str(window, "geometry"),
        window_state=_pick_optional_str(window, "state"),
        rail_collapsed=_pick_bool(shell, "rail_collapsed", defaults.rail_collapsed),
        onboarding_done=_pick_bool(onboarding, "done", defaults.onboarding_done),
        column_widths=_column_widths(entries.get("column_widths")),
    )


def apply_ui(
    document: dict[str, Any], preferences: UiPreferences
) -> dict[str, Any]:
    """Write every known UI preference into ``document`` (in place)."""
    window = _table(document, "window")
    if preferences.window_geometry is None:
        window.pop("geometry", None)
    else:
        window["geometry"] = str(preferences.window_geometry)
    if preferences.window_state is None:
        window.pop("state", None)
    else:
        window["state"] = str(preferences.window_state)
    appearance = _table(document, "appearance")
    appearance["theme"] = str(preferences.theme)
    appearance["motion"] = str(preferences.motion)
    _table(document, "i18n")["language"] = str(preferences.language)
    entries = _table(document, "entries")
    widths = {
        str(key): int(width) for key, width in preferences.column_widths.items()
    }
    if widths:
        entries["column_widths"] = widths
    else:
        entries.pop("column_widths", None)
    _table(document, "shell")["rail_collapsed"] = bool(
        preferences.rail_collapsed
    )
    _table(document, "onboarding")["done"] = bool(preferences.onboarding_done)
    return document


def _table(document: dict[str, Any], name: str) -> dict[str, Any]:
    table = document.get(name)
    if not isinstance(table, dict):
        table = {}
        document[name] = table
    return table


class TomlUiSettings:
    """``ports.settings.UiSettings`` over ``data_dir/ui.toml``.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._path = Path(path)

    def path(self) -> str:
        return os.fspath(self._path)

    def load(self) -> UiPreferences:
        document, _valid = load_toml_document(self._path)
        return parse_ui(document)

    def save(self, preferences: UiPreferences) -> None:
        document, valid = load_toml_document(self._path)
        if not valid:
            raise StorageError(
                "refusing to overwrite an unparsable ui.toml",
                code=CONFIG_INVALID_CODE,
                path=os.fspath(self._path),
            )
        apply_ui(document, preferences)
        atomic_write_bytes(
            self._path, dump_toml(document), error_code="STORE_IO"
        )

    # -- QSettings-compatible shim (MainWindow reads these two keys) --------
    # ADR-019 removes QSettings from the application path, but MainWindow is a
    # view-layer class that must not import ``infrastructure``. It therefore
    # talks to a tiny value/setValue interface; this adapter implements it so
    # the composition root can inject TOML-backed preferences without a UI-layer
    # import of the adapter. Tests may still pass a real QSettings.
    def value(self, key: str, default: object = None) -> object:
        preferences = self.load()
        if key == SETTINGS_KEY_THEME:
            return preferences.theme
        if key == SETTINGS_KEY_LANGUAGE:
            return preferences.language
        if key == "window/geometry":
            return preferences.window_geometry
        if key == "shell/rail_collapsed":
            return preferences.rail_collapsed
        return default

    def setValue(self, key: str, value: object) -> None:
        preferences = self.load()
        if key == SETTINGS_KEY_THEME:
            preferences = replace(preferences, theme=str(value))
        elif key == SETTINGS_KEY_LANGUAGE:
            preferences = replace(preferences, language=str(value))
        elif key == "window/geometry":
            preferences = replace(
                preferences, window_geometry=None if value is None else str(value)
            )
        elif key == "shell/rail_collapsed":
            preferences = replace(preferences, rail_collapsed=bool(value))
        else:
            return
        self.save(preferences)

    def sync(self) -> None:
        """QSettings compatibility: every ``setValue`` already replaced the file."""



__all__ = ["TomlUiSettings", "apply_ui", "parse_ui"]
