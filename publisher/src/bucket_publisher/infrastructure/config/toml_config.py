"""``config.toml`` adapter (``ports.settings.ConfigStore``) plus the TOML codec.

Business configuration lives in ``data_dir/config.toml`` — never in the
database.  Reads use stdlib ``tomllib``; writes go through a small, dependency
free TOML emitter and then :func:`atomic_write_bytes` (mkstemp in the same
directory -> fsync -> ``os.replace``).

Rules enforced here (ARCHITECTURE section 9):

* missing keys fall back to the ``ports.settings`` dataclass defaults;
* a syntactically broken file returns defaults and is **never** overwritten
  (``config.invalid`` is logged and the bytes stay for diagnostics);
* unknown keys/sections are preserved on write so a newer version's file is not
  silently truncated by an older one.
"""

from __future__ import annotations

import logging
import os
import re
import tomllib
from collections.abc import Mapping as MappingABC
from dataclasses import fields, replace
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, Final, MutableMapping

from ...domain.errors import StorageError
from ...ports.settings import (
    AppConfig,
    ExportSettings,
    ProbeSettings,
    UploadSettings,
)
from .atomic import atomic_write_bytes

logger = logging.getLogger(__name__)

CONFIG_INVALID_CODE: Final[str] = "STORE_CONFIG_INVALID"

_BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")
_UPLOAD_FIELDS: Final[tuple[str, ...]] = tuple(f.name for f in fields(UploadSettings))
_PROBE_FIELDS: Final[tuple[str, ...]] = tuple(f.name for f in fields(ProbeSettings))


# --------------------------------------------------------------------------- #
# TOML encoding (stdlib only: tomlkit is not a runtime dependency here)
# --------------------------------------------------------------------------- #
def _quote(value: str) -> str:
    """Render a TOML basic string; non-ASCII is written as-is (UTF-8)."""
    chunks: list[str] = ['"']
    for char in value:
        codepoint = ord(char)
        if char == '"':
            chunks.append('\\"')
        elif char == "\\":
            chunks.append("\\\\")
        elif char == "\b":
            chunks.append("\\b")
        elif char == "\t":
            chunks.append("\\t")
        elif char == "\n":
            chunks.append("\\n")
        elif char == "\f":
            chunks.append("\\f")
        elif char == "\r":
            chunks.append("\\r")
        elif codepoint < 0x20 or codepoint == 0x7F:
            chunks.append(f"\\u{codepoint:04X}")
        else:
            chunks.append(char)
    chunks.append('"')
    return "".join(chunks)


def _key(value: str) -> str:
    return value if _BARE_KEY.match(value) else _quote(value)


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value != value:  # NaN
            return "nan"
        if value in (float("inf"), float("-inf")):
            return "inf" if value > 0 else "-inf"
        return repr(value)
    if isinstance(value, str):
        return _quote(value)
    if isinstance(value, datetime):
        return _quote(value.isoformat())
    if isinstance(value, (date, time)):
        return _quote(value.isoformat())
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_scalar(item) for item in value) + "]"
    if value is None:
        return '""'
    return _quote(str(value))


def _is_table(value: Any) -> bool:
    return isinstance(value, MappingABC)


def _is_array_of_tables(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and bool(value)
        and all(_is_table(item) for item in value)
    )


def _table_parts(table: MappingABC[str, Any]) -> tuple[list[tuple[str, Any]], list[tuple[str, Any]]]:
    scalars = [
        (str(key), value)
        for key, value in table.items()
        if not _is_table(value)
        and not _is_array_of_tables(value)
        and value is not None
    ]
    subtables = [
        (str(key), value) for key, value in table.items() if _is_table(value)
    ]
    return scalars, subtables


def _emit_table(
    lines: list[str],
    path: list[str],
    table: MappingABC[str, Any],
    *,
    array_table: bool = False,
) -> None:
    scalars, subtables = _table_parts(table)
    array_tables = [
        (str(key), value)
        for key, value in table.items()
        if _is_array_of_tables(value)
    ]
    if lines:
        lines.append("")
    header = ".".join(_key(part) for part in path)
    if array_table:
        lines.append(f"[[{header}]]")
    else:
        lines.append(f"[{header}]")
    for key, value in scalars:
        lines.append(f"{_key(key)} = {_scalar(value)}")
    for key, value in subtables:
        _emit_table(lines, [*path, key], value)
    for key, value in array_tables:
        for item in value:
            _emit_table(lines, [*path, key], item, array_table=True)


def dump_toml(document: MappingABC[str, Any]) -> bytes:
    """Serialise a TOML document (scalars + tables/arrays of tables) to UTF-8."""
    lines: list[str] = []
    for key, value in document.items():
        if _is_table(value) or _is_array_of_tables(value) or value is None:
            continue
        lines.append(f"{_key(str(key))} = {_scalar(value)}")
    for key, value in document.items():
        if _is_table(value):
            _emit_table(lines, [str(key)], value)
        elif _is_array_of_tables(value):
            for item in value:
                _emit_table(lines, [str(key)], item, array_table=True)
    if not lines:
        return b""
    return ("\n".join(lines) + "\n").encode("utf-8")


# --------------------------------------------------------------------------- #
# reading
# --------------------------------------------------------------------------- #
def load_toml_document(
    path: str | os.PathLike[str],
) -> tuple[dict[str, Any], bool]:
    """Read a TOML file.

    Returns ``(document, valid)``.  A missing file is ``({}, True)`` (defaults);
    a broken file is ``({}, False)`` and is left untouched on disk.  The caller
    writes back only when ``valid`` is true.
    """
    target = os.fspath(path)
    try:
        with open(target, "rb") as handle:
            data = tomllib.load(handle)
    except FileNotFoundError:
        return {}, True
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        logger.warning("config.invalid path=%s error=%s", target, exc)
        return {}, False
    except OSError as exc:
        logger.warning("config.invalid path=%s error=%s", target, exc)
        return {}, False
    if not isinstance(data, dict):
        logger.warning("config.invalid path=%s error=not-a-table", target)
        return {}, False
    return data, True


def section(document: MappingABC[str, Any], name: str) -> MappingABC[str, Any]:
    """Return ``document[name]`` if it is a table, else an empty mapping."""
    value = document.get(name)
    return value if _is_table(value) else {}


def _pick_int(document: MappingABC[str, Any], key: str, default: int) -> int:
    value = document.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return int(value)


def _pick_float(document: MappingABC[str, Any], key: str, default: float) -> float:
    value = document.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return float(value)


def _pick_str(document: MappingABC[str, Any], key: str, default: str) -> str:
    value = document.get(key, default)
    return value if isinstance(value, str) else default


def _pick_optional_str(
    document: MappingABC[str, Any], key: str
) -> str | None:
    value = document.get(key)
    return value if isinstance(value, str) else None


def _pick_datetime(document: MappingABC[str, Any], key: str) -> datetime | None:
    value = document.get(key)
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def merge_section_defaults(document: MappingABC[str, Any], target: Any) -> Any:
    """Merge a section's fields over ``target``'s dataclass defaults."""
    updates: dict[str, Any] = {}
    for field_info in fields(target):
        default = getattr(target, field_info.name)
        if isinstance(default, bool):
            value = document.get(field_info.name, default)
            updates[field_info.name] = value if isinstance(value, bool) else default
        elif isinstance(default, int):
            updates[field_info.name] = _pick_int(
                document, field_info.name, default
            )
        elif isinstance(default, float):
            updates[field_info.name] = _pick_float(
                document, field_info.name, default
            )
        elif isinstance(default, str):
            updates[field_info.name] = _pick_str(
                document, field_info.name, default
            )
    return replace(target, **updates)


def parse_config(document: MappingABC[str, Any]) -> AppConfig:
    """Build an immutable :class:`AppConfig` from a parsed ``config.toml``."""
    workspace = section(document, "workspace")
    active_raw = workspace.get("active_profile_id")
    active_profile_id = (
        active_raw
        if isinstance(active_raw, int) and not isinstance(active_raw, bool)
        else None
    )
    upload = merge_section_defaults(section(document, "upload"), UploadSettings())
    probe = merge_section_defaults(section(document, "probe"), ProbeSettings())
    export_section = section(document, "export")
    export = ExportSettings(
        default_dir=_pick_str(export_section, "default_dir", ""),
        last_path=_pick_optional_str(export_section, "last_path"),
        last_sha256=_pick_optional_str(export_section, "last_sha256"),
        last_at=_pick_datetime(export_section, "last_at"),
    )
    return AppConfig(
        active_profile_id=active_profile_id,
        upload=upload,
        probe=probe,
        export=export,
        config_version=max(1, _pick_int(document, "config_version", 1)),
    )


def _ensure_table(
    document: MutableMapping[str, Any], name: str
) -> MutableMapping[str, Any]:
    table = document.get(name)
    if not isinstance(table, dict):
        table = {}
        document[name] = table
    return table


def apply_config(
    document: MutableMapping[str, Any], config: AppConfig
) -> MutableMapping[str, Any]:
    """Write every known key of ``config`` into ``document`` (in place)."""
    document["config_version"] = int(config.config_version)
    workspace = _ensure_table(document, "workspace")
    if config.active_profile_id is None:
        workspace.pop("active_profile_id", None)
    else:
        workspace["active_profile_id"] = int(config.active_profile_id)
    upload = _ensure_table(document, "upload")
    for name in _UPLOAD_FIELDS:
        upload[name] = getattr(config.upload, name)
    probe = _ensure_table(document, "probe")
    for name in _PROBE_FIELDS:
        probe[name] = getattr(config.probe, name)
    export = _ensure_table(document, "export")
    export["default_dir"] = str(config.export.default_dir)
    if config.export.last_path is None:
        export.pop("last_path", None)
    else:
        export["last_path"] = str(config.export.last_path)
    if config.export.last_sha256 is None:
        export.pop("last_sha256", None)
    else:
        export["last_sha256"] = str(config.export.last_sha256)
    if config.export.last_at is None:
        export.pop("last_at", None)
    else:
        export["last_at"] = config.export.last_at.isoformat()
    return document


# --------------------------------------------------------------------------- #
# the adapter
# --------------------------------------------------------------------------- #
class TomlConfigStore:
    """``ports.settings.ConfigStore`` over ``data_dir/config.toml``."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._path = Path(path)

    def path(self) -> str:
        return os.fspath(self._path)

    def load(self) -> AppConfig:
        document, _valid = load_toml_document(self._path)
        return parse_config(document)

    def save(self, config: AppConfig) -> None:
        document = self._writable_document()
        apply_config(document, config)
        self._write(document)

    def set_active_profile(self, profile_id: int | None) -> None:
        config = self.load()
        self.save(config.with_active_profile(profile_id))

    def set_export_result(self, *, path: str, sha256: str, at: datetime) -> None:
        config = self.load()
        export = replace(
            config.export, last_path=path, last_sha256=sha256, last_at=at
        )
        self.save(replace(config, export=export))

    # -- internals --------------------------------------------------------- #
    def _writable_document(self) -> dict[str, Any]:
        document, valid = load_toml_document(self._path)
        if not valid:
            raise StorageError(
                "refusing to overwrite an unparsable config.toml",
                code=CONFIG_INVALID_CODE,
                path=os.fspath(self._path),
            )
        return dict(document)

    def _write(self, document: MappingABC[str, Any]) -> None:
        atomic_write_bytes(
            self._path, dump_toml(document), error_code="STORE_IO"
        )


__all__ = [
    "CONFIG_INVALID_CODE",
    "TomlConfigStore",
    "apply_config",
    "dump_toml",
    "load_toml_document",
    "merge_section_defaults",
    "parse_config",
    "section",
]
