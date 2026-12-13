"""``plugin.toml`` parsing and manifest validation (PLUGIN-CONTRACT section 3).

Two rules shape this module:

* Validation **never raises** on bad input. A broken manifest is a diagnostic
  (stable ``plugin.error.manifest.*`` code) plus a ``None`` manifest, so the
  loader can quarantine one plugin and keep starting.
* Parsing uses :mod:`tomllib` (standard library). The host must not need a
  third-party TOML library just to read a manifest, and a plugin directory is
  untrusted input long before it is imported.

The order inside :func:`parse_manifest` is fixed by the contract table
(id, name, version, api_version, min_app_version, entry, capabilities,
permissions, locales, priority, description) so diagnostics list the most
important failure first, and the loader can quote ``first code`` as the
``state.toml`` reason.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..constants import APP_VERSION
from ..plugin_api import (
    KNOWN_CAPABILITIES,
    KNOWN_PERMISSIONS,
    PLUGIN_API_VERSION,
    PluginManifest,
)
from .diagnostics import Codes, DiagnosticSink, PluginDiagnostic

#: Reverse-domain id: lowercase, at least two segments, one of ``.``/``-``.
ID_PATTERN = re.compile(r"^[a-z0-9]+(?:[.-][a-z0-9][a-z0-9-]*)+$")
ID_MAX_LENGTH = 96
#: Claiming these prefixes would impersonate a builtin (section 3).
FORBIDDEN_ID_PREFIXES: tuple[str, ...] = ("bucket_publisher", "sys", "builtin")
NAME_MIN_LENGTH, NAME_MAX_LENGTH = 1, 64
DESCRIPTION_MAX_LENGTH = 512
PRIORITY_MIN, PRIORITY_MAX = -1000, 1000
#: ``MAJOR.MINOR.PATCH`` with optional ``-prerelease`` and ``+build``.
SEMVER_PATTERN = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?"
    r"(?:\+[0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*)?$"
)
#: Loose BCP-47: a 2-3 letter language subtag plus ``-``-separated subtags.
LOCALE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
#: A dotted module path inside the plugin directory.
ENTRY_MODULE_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
ENTRY_ATTR_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MANIFEST_FILE_NAME = "plugin.toml"
MANIFEST_TABLE = "plugin"


@dataclass(frozen=True, slots=True)
class ManifestResult:
    """Outcome of one manifest read: a manifest, diagnostics, and a verdict."""

    manifest: PluginManifest | None
    diagnostics: tuple[PluginDiagnostic, ...]

    @property
    def ok(self) -> bool:
        return self.manifest is not None

    @property
    def first_code(self) -> str | None:
        """First error code, suitable for ``state.toml``'s ``last_error``."""
        for diagnostic in self.diagnostics:
            if diagnostic.severity == "error":
                return diagnostic.code
        return None


def version_tuple(value: str) -> tuple[int, int, int]:
    """``MAJOR.MINOR.PATCH`` as a 3-tuple, ignoring prerelease/build (section 8).

    Raises ``ValueError`` on malformed input; callers turn that into
    ``plugin.error.manifest.bad_version``.
    """
    core = value.split("+", 1)[0].split("-", 1)[0].split(".")
    if not 1 <= len(core) <= 3 or not all(part.isdigit() for part in core):
        raise ValueError(f"not a semantic version: {value!r}")
    padded = (core + ["0", "0"])[:3]
    return int(padded[0]), int(padded[1]), int(padded[2])


def is_semver(value: str) -> bool:
    """Full ``MAJOR.MINOR.PATCH[-pre][+build]`` check (stricter than parsing)."""
    return bool(SEMVER_PATTERN.match(value)) and _semver_numbers_are_sane(value)


def _semver_numbers_are_sane(value: str) -> bool:
    try:
        version_tuple(value)
    except ValueError:
        return False
    return True


def validate_plugin_id(value: str) -> tuple[bool, str]:
    """Return ``(ok, reason)`` for a plugin id per the section 3 table."""
    if not isinstance(value, str) or not value:
        return False, "empty"
    if len(value) > ID_MAX_LENGTH:
        return False, "too_long"
    if not ID_PATTERN.match(value):
        return False, "pattern"
    for prefix in FORBIDDEN_ID_PREFIXES:
        if value == prefix or value.startswith(prefix + ".") or value.startswith(prefix + "-"):
            return False, "reserved_prefix"
    return True, ""


def _entry_parts(value: Any) -> tuple[str, str, str]:
    """Split ``module:attribute``; return ``(module, attr, error_reason)``."""
    if not isinstance(value, str) or not value.strip():
        return "", "", "missing"
    module, sep, attr = value.partition(":")
    if not sep:
        return "", "", "format"
    module, attr = module.strip(), attr.strip()
    if not ENTRY_MODULE_PATTERN.match(module) or not ENTRY_ATTR_PATTERN.match(attr):
        return "", "", "format"
    if module == "bucket_publisher" or module.startswith("bucket_publisher."):
        return "", "", "reserved_prefix"
    return module, attr, ""


def parse_manifest(
    data: Mapping[str, Any],
    *,
    sink: DiagnosticSink | None = None,
    plugin_id_hint: str = "",
    app_version: str = APP_VERSION,
    api_version: int = PLUGIN_API_VERSION,
) -> ManifestResult:
    """Validate a decoded ``plugin.toml`` mapping (never raises).

    ``plugin_id_hint`` is the directory name; it is only used to label
    diagnostics when the ``id`` field itself is unreadable.
    """
    sink = sink or DiagnosticSink()
    label = plugin_id_hint or "plugin"
    errors: list[PluginDiagnostic] = []
    warnings: list[PluginDiagnostic] = []

    def fail(code: str, **params: object) -> None:
        errors.append(sink.emit(label, "error", code, params=params, scope="manifest"))

    table = data.get(MANIFEST_TABLE) if isinstance(data, Mapping) else None
    if not isinstance(table, Mapping):
        fail(Codes.MANIFEST_MISSING_FIELD, field=MANIFEST_TABLE)
        return ManifestResult(None, tuple(errors))

    # -- id -----------------------------------------------------------------
    raw_id = table.get("id")
    raw_id = raw_id if isinstance(raw_id, str) else ""
    if not raw_id:
        fail(Codes.MANIFEST_MISSING_FIELD, field="id")
        plugin_id = plugin_id_hint or "plugin"
    else:
        ok, why = validate_plugin_id(raw_id)
        plugin_id = raw_id
        label = raw_id
        if not ok:
            fail(Codes.MANIFEST_BAD_ID, id=raw_id, reason=why)

    # -- name ---------------------------------------------------------------
    raw_name = table.get("name")
    name = raw_name if isinstance(raw_name, str) else ""
    if not name.strip():
        fail(Codes.MANIFEST_MISSING_FIELD, field="name")
    elif not NAME_MIN_LENGTH <= len(name) <= NAME_MAX_LENGTH:
        fail(Codes.MANIFEST_MISSING_FIELD, field="name", length=len(name))

    # -- version ------------------------------------------------------------
    raw_version = table.get("version")
    version = raw_version if isinstance(raw_version, str) else ""
    if not version:
        fail(Codes.MANIFEST_MISSING_FIELD, field="version")
    elif not is_semver(version):
        fail(Codes.MANIFEST_BAD_VERSION, value=version)

    # -- api_version --------------------------------------------------------
    raw_api = table.get("api_version")
    if not isinstance(raw_api, int) or isinstance(raw_api, bool):
        fail(Codes.MANIFEST_MISSING_FIELD, field="api_version")
        api = 0
    else:
        api = raw_api
        if api > api_version:
            fail(Codes.MANIFEST_API_TOO_NEW, need=api, host=api_version)
        elif api < 1:
            fail(Codes.MANIFEST_API_TOO_OLD, need=api, host=api_version)

    # -- min_app_version ----------------------------------------------------
    raw_min = table.get("min_app_version")
    min_app = raw_min if isinstance(raw_min, str) else ""
    if not min_app:
        fail(Codes.MANIFEST_MISSING_FIELD, field="min_app_version")
    elif not is_semver(min_app):
        fail(Codes.MANIFEST_BAD_VERSION, value=min_app, field="min_app_version")
    else:
        try:
            if version_tuple(min_app) > version_tuple(app_version):
                fail(Codes.APP_TOO_OLD, need=min_app, have=app_version)
        except ValueError:  # pragma: no cover - is_semver already rejected this
            fail(Codes.MANIFEST_BAD_VERSION, value=min_app, field="min_app_version")

    # -- entry --------------------------------------------------------------
    entry_module, entry_attr, entry_reason = _entry_parts(table.get("entry"))
    if entry_reason:
        fail(
            Codes.MANIFEST_ENTRY_MISSING,
            module=str(table.get("entry", "")),
            reason=entry_reason,
        )

    # -- capabilities -------------------------------------------------------
    raw_caps = table.get("capabilities")
    capabilities: tuple[str, ...] = ()
    if not isinstance(raw_caps, list) or not all(isinstance(c, str) for c in raw_caps):
        fail(Codes.MANIFEST_MISSING_FIELD, field="capabilities", want="list[str]")
    else:
        seen: list[str] = []
        for capability in raw_caps:
            if capability not in KNOWN_CAPABILITIES:
                fail(Codes.MANIFEST_UNKNOWN_CAPABILITY, cap=capability)
                continue
            if capability in seen:
                warnings.append(
                    sink.emit(
                        label,
                        "warning",
                        Codes.MANIFEST_DUPLICATE_CAPABILITY,
                        params={"cap": capability},
                        scope="manifest",
                    )
                )
                continue
            seen.append(capability)
        capabilities = tuple(seen)

    # -- permissions --------------------------------------------------------
    raw_perms = table.get("permissions")
    permissions: tuple[str, ...] = ()
    if not isinstance(raw_perms, list) or not all(isinstance(p, str) for p in raw_perms):
        fail(Codes.MANIFEST_MISSING_FIELD, field="permissions", want="list[str]")
    else:
        kept: list[str] = []
        for permission in raw_perms:
            if permission not in KNOWN_PERMISSIONS:
                fail(Codes.MANIFEST_UNKNOWN_PERMISSION, perm=permission)
                continue
            if permission not in kept:
                kept.append(permission)
        permissions = tuple(kept)

    # -- locales ------------------------------------------------------------
    raw_locales = table.get("locales")
    locales: tuple[str, ...] = ()
    if raw_locales is not None:
        if not isinstance(raw_locales, list) or not all(isinstance(l, str) for l in raw_locales):
            fail(Codes.MANIFEST_BAD_LOCALE, value="<not a list of strings>")
        else:
            kept_locales: list[str] = []
            for locale in raw_locales:
                if not LOCALE_PATTERN.match(locale):
                    fail(Codes.MANIFEST_BAD_LOCALE, value=locale)
                    continue
                if locale not in kept_locales:
                    kept_locales.append(locale)
            locales = tuple(kept_locales)

    # -- priority -----------------------------------------------------------
    raw_priority = table.get("priority", 0)
    priority = 0
    if isinstance(raw_priority, bool) or not isinstance(raw_priority, int):
        fail(Codes.MANIFEST_BAD_PRIORITY, value=str(raw_priority))
    elif not PRIORITY_MIN <= raw_priority <= PRIORITY_MAX:
        fail(Codes.MANIFEST_BAD_PRIORITY, value=raw_priority)
    else:
        priority = raw_priority

    # -- description / description_key -------------------------------------
    description = table.get("description", "")
    if description and not isinstance(description, str):
        fail(Codes.MANIFEST_MISSING_FIELD, field="description", want="str")
        description = ""
    description_key = table.get("description_key", "")
    if description_key and not isinstance(description_key, str):
        fail(Codes.MANIFEST_BAD_KEY, field="description_key", reason="not_a_string")
        description_key = ""
    if isinstance(description, str) and len(description) > DESCRIPTION_MAX_LENGTH:
        fail(Codes.MANIFEST_BAD_KEY, field="description", reason="too_long")
    if isinstance(description_key, str) and description_key:
        if len(description_key) > DESCRIPTION_MAX_LENGTH:
            fail(Codes.MANIFEST_BAD_KEY, field="description_key", reason="too_long")
        elif not description_key.startswith(f"plugin.{plugin_id}."):
            fail(Codes.MANIFEST_BAD_KEY, field="description_key", reason="prefix")

    if errors:
        return ManifestResult(None, tuple(errors) + tuple(warnings))

    manifest = PluginManifest(
        id=plugin_id,
        name=name,
        version=version,
        api_version=api,
        min_app_version=min_app,
        entry_module=entry_module,
        entry_attr=entry_attr,
        capabilities=capabilities,
        permissions=permissions,
        locales=locales,
        priority=priority,
        description=description if isinstance(description, str) else "",
        description_key=description_key if isinstance(description_key, str) else "",
    )
    return ManifestResult(manifest, tuple(warnings))


def load_manifest_file(
    path: str | Path,
    *,
    sink: DiagnosticSink | None = None,
    app_version: str = APP_VERSION,
) -> ManifestResult:
    """Read and validate ``<plugin_dir>/plugin.toml``; never raises on content."""
    sink = sink or DiagnosticSink()
    file_path = Path(path)
    label = file_path.parent.name or "plugin"
    try:
        raw = file_path.read_bytes()
    except OSError as exc:
        diagnostic = sink.emit(
            label,
            "error",
            Codes.MANIFEST_MISSING_FIELD,
            params={"field": MANIFEST_FILE_NAME, "reason": type(exc).__name__},
            scope="manifest",
        )
        return ManifestResult(None, (diagnostic,))
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        diagnostic = sink.emit(
            label,
            "error",
            Codes.MANIFEST_BAD_TOML,
            params={"detail": f"{type(exc).__name__}: {exc}"},
            scope="manifest",
        )
        return ManifestResult(None, (diagnostic,))
    return parse_manifest(data, sink=sink, plugin_id_hint=label, app_version=app_version)


def read_manifest_table(path: str | Path) -> dict[str, Any]:
    """Best-effort raw ``[plugin]`` table for diagnostics; ``{}`` on any error."""
    try:
        data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return {}
    table = data.get(MANIFEST_TABLE)
    return dict(table) if isinstance(table, Mapping) else {}


def manifest_from_mapping(
    data: Mapping[str, Any],
    *,
    app_version: str = APP_VERSION,
    sink: DiagnosticSink | None = None,
) -> PluginManifest | None:
    """Convenience wrapper returning ``None`` when validation fails."""
    return parse_manifest(data, sink=sink, app_version=app_version).manifest


def iter_error_codes(result: ManifestResult) -> Iterable[str]:
    """All error codes in declaration order (diagnostics, not de-duplicated)."""
    return (diagnostic.code for diagnostic in result.diagnostics if diagnostic.severity == "error")


__all__ = [
    "DESCRIPTION_MAX_LENGTH",
    "ENTRY_ATTR_PATTERN",
    "ENTRY_MODULE_PATTERN",
    "FORBIDDEN_ID_PREFIXES",
    "ID_MAX_LENGTH",
    "ID_PATTERN",
    "LOCALE_PATTERN",
    "MANIFEST_FILE_NAME",
    "MANIFEST_TABLE",
    "ManifestResult",
    "NAME_MAX_LENGTH",
    "PRIORITY_MAX",
    "PRIORITY_MIN",
    "SEMVER_PATTERN",
    "is_semver",
    "iter_error_codes",
    "load_manifest_file",
    "manifest_from_mapping",
    "parse_manifest",
    "read_manifest_table",
    "validate_plugin_id",
    "version_tuple",
]
