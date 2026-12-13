"""The extension registry behind ``PluginContext.register_*``.

PLUGIN-CONTRACT section 6: ``activate`` receives exactly one object, and the
``register_*`` methods are the *only* way a plugin contributes behaviour. Two
guarantees live here:

* **Declaration is binding.** Registering a point the manifest did not declare
  raises :class:`~bucket_publisher.plugin_api.ContractMismatch` immediately
  (inside ``activate``), because silently accepting it would make "declared
  capabilities are the truth" a lie.
* **The registry closes.** Once ``activate`` returns, every ``register_*``
  raises :class:`~bucket_publisher.plugin_api.RegistrationClosedError`;
  registering from a timer or event handler is a programming error, not a
  feature.

The registry stores objects, it never calls them. In particular it never calls
``page_descriptor()``/``create_page()``: mounting a page is View/Controller work
(``ui/``), and this milestone intentionally stubs it — entries and diagnostics
are the whole delivery. Identifier derivation therefore only reads plain id
attributes (``backend_id`` …) and otherwise falls back to a positional id. A
later controller reads ``registry.entries(UI_PAGE)`` and calls the descriptor
itself on ``T-main``; the host never builds a widget.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from ..plugin_api import (
    ContractMismatch,
    ExtensionPoint,
    PluginEvents,
    PluginLogger,
    PluginManifest,
    PluginPaths,
    PluginSettings,
    RegistrationClosedError,
    SettingField,
    Translator,
    redact,
)
from .diagnostics import Codes, DiagnosticSink

#: Which attribute names an extension object may use as its stable id.
_ID_ATTRIBUTES: dict[ExtensionPoint, tuple[str, ...]] = {
    ExtensionPoint.STORAGE_BACKEND: ("backend_id",),
    ExtensionPoint.SOURCE_PROVIDER: ("source_id",),
    ExtensionPoint.EXPORTER: ("exporter_id",),
    ExtensionPoint.VALIDATOR: ("validator_id",),
    ExtensionPoint.UI_PAGE: ("page_id",),
    ExtensionPoint.UI_ACTION: ("action_id",),
    ExtensionPoint.SETTINGS_SECTION: ("section_id",),
    ExtensionPoint.LIFECYCLE: (),
}

#: Settings field names that must never be declared as plugin settings (9.3).
_SECRET_FIELD_PATTERN = re.compile(
    r"(?i)(secret|token|password|passwd|credential|private_key|access_key)"
)
_SETTINGS_VALUE_MAX_BYTES = 4096


@dataclass(frozen=True, slots=True)
class RegisteredExtension:
    """One registered extension point instance."""

    plugin_id: str
    point: ExtensionPoint
    extension_id: str
    priority: int
    obj: Any
    order: int = 0

    @property
    def sort_key(self) -> tuple[int, str, str]:
        """Section 2 ordering: higher priority first, then id (reproducible)."""
        return (-self.priority, self.extension_id, self.plugin_id)


def derive_extension_id(
    point: ExtensionPoint,
    obj: Any,
    *,
    plugin_id: str,
    index: int,
) -> str:
    """Best-effort stable id; never runs plugin logic and never raises."""
    for attribute in _ID_ATTRIBUTES.get(point, ()):
        try:
            value = getattr(obj, attribute, None)
        except Exception:  # pragma: no cover - defensive against odd properties
            value = None
        if isinstance(value, str) and value:
            return value
    return f"{plugin_id}:{point.value}:{index}"


class ExtensionRegistry:
    """Collects ``register_*`` calls for one plugin and can be queried later.

    ``manifest=None`` means "developer entry-point plugin": it has no manifest
    (PLUGIN-CONTRACT section 4), so the declaration check is skipped for it and
    only host diagnostics record that it is a dev build.
    """

    def __init__(self, manifest: PluginManifest | None, *, plugin_id: str | None = None) -> None:
        self._manifest = manifest
        self._plugin_id = (
            manifest.id if manifest is not None else (plugin_id or "entry-point")
        )
        self._closed = False
        self._entries: list[RegisteredExtension] = []
        self._registered_points: set[ExtensionPoint] = set()

    # -- identity --------------------------------------------------------

    @property
    def manifest(self) -> PluginManifest | None:
        return self._manifest

    @property
    def plugin_id(self) -> str:
        return self._plugin_id

    @property
    def priority(self) -> int:
        return self._manifest.priority if self._manifest is not None else 0
    @property
    def is_closed(self) -> bool:
        return self._closed

    # -- registration ----------------------------------------------------

    def register(self, point: ExtensionPoint, obj: Any) -> RegisteredExtension:
        """Record one extension object; enforce declaration and open state."""
        point = ExtensionPoint(point)
        if self._closed:
            raise RegistrationClosedError(point)
        if self._manifest is not None and not self._manifest.declares(point):
            raise ContractMismatch(point, plugin_id=self._manifest.id)
        extension = RegisteredExtension(
            plugin_id=self.plugin_id,
            point=point,
            extension_id=derive_extension_id(
                point, obj, plugin_id=self.plugin_id, index=len(self._entries)
            ),
            priority=self.priority,
            obj=obj,
            order=len(self._entries),
        )
        self._entries.append(extension)
        self._registered_points.add(point)
        return extension

    def close(self) -> None:
        """Close the registry; called by the loader right after ``activate``."""
        self._closed = True

    def reopen(self) -> None:  # pragma: no cover - only the loader decides
        self._closed = False

    # -- queries ---------------------------------------------------------

    def entries(self, point: ExtensionPoint | str | None = None) -> tuple[RegisteredExtension, ...]:
        """Registered entries, optionally for one point, in contract order."""
        selected = [
            entry
            for entry in self._entries
            if point is None or entry.point == ExtensionPoint(point)
        ]
        selected.sort(key=lambda entry: entry.sort_key)
        return tuple(selected)

    def registered_points(self) -> frozenset[ExtensionPoint]:
        return frozenset(self._registered_points)

    def declared_points(self) -> frozenset[ExtensionPoint]:
        if self._manifest is None:
            return frozenset()
        return frozenset(ExtensionPoint(cap) for cap in self._manifest.capabilities)

    def missing_declared(self) -> tuple[ExtensionPoint, ...]:
        """Declared capabilities that never registered anything (section 3)."""
        if self._manifest is None:
            return ()
        return tuple(
            point
            for point in (ExtensionPoint(cap) for cap in self._manifest.capabilities)
            if point not in self._registered_points
        )

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for entry in self._entries:
            counts[entry.point.value] = counts.get(entry.point.value, 0) + 1
        return counts

    def __len__(self) -> int:
        return len(self._entries)


# ---------------------------------------------------------------------------
# Facades handed out through PluginContext
# ---------------------------------------------------------------------------


class HostPluginLogger:
    """``ctx.log``: event-key logging that is redacted before it is stored."""

    def __init__(self, plugin_id: str, sink: DiagnosticSink) -> None:
        self._plugin_id = plugin_id
        self._sink = sink

    def info(self, event_key: str, **fields: Any) -> None:
        self._sink.emit(self._plugin_id, "info", event_key, params=dict(fields), scope="log")

    def warning(self, event_key: str, **fields: Any) -> None:
        self._sink.emit(self._plugin_id, "warning", event_key, params=dict(fields), scope="log")

    def error(self, event_key: str, **fields: Any) -> None:
        self._sink.emit(self._plugin_id, "error", event_key, params=dict(fields), scope="log")


class HostTranslator:
    """``ctx.i18n``: same lookup chain as the host, ``plugin.<id>.`` prefix."""

    FALLBACK_TEXT = "\u2014"  # em dash, section 10: never show the key name

    def __init__(self, plugin_id: str, translator: object | None = None) -> None:
        self._plugin_id = plugin_id
        self._translator = translator

    def prefix(self, key: str) -> str:
        full_prefix = f"plugin.{self._plugin_id}."
        return key if key.startswith(full_prefix) else f"{full_prefix}{key}"

    def tr(self, key: str, default: str = "", **params: Any) -> str:
        full_key = self.prefix(key)
        if self._translator is not None:
            try:
                text = self._translator.tr(full_key, default, **params)  # type: ignore[attr-defined]
            except Exception:  # pragma: no cover - a broken host translator
                text = ""
            if isinstance(text, str) and text and text != full_key:
                return text
        text = default or self.FALLBACK_TEXT
        if not params:
            return text
        try:
            return text.format(**params)
        except (KeyError, IndexError, ValueError):
            return text


class HostPluginSettings:
    """``ctx.settings``: declared fields only, secret fields refused (9.3).

    Persistence to ``data_dir/plugins/<id>/config.toml`` belongs to the settings
    milestone and is deliberately **not** implemented here: this milestone
    writes exactly one state file (``data_dir/plugins/state.toml``) and keeps
    setting values in memory, so a bad early implementation cannot leave
    secrets on disk.
    """

    def __init__(
        self,
        plugin_id: str,
        *,
        fields: Iterable[SettingField] = (),
        sink: DiagnosticSink | None = None,
    ) -> None:
        self._plugin_id = plugin_id
        self._sink = sink or DiagnosticSink()
        self._fields: dict[str, SettingField] = {}
        self._values: dict[str, Any] = {}
        for field in fields:
            self.declare(field)

    def declare(self, field: SettingField) -> None:
        if _SECRET_FIELD_PATTERN.search(field.name):
            self._sink.emit(
                self._plugin_id,
                "error",
                Codes.SETTINGS_SECRET_FIELD,
                params={"field": field.name},
                scope="settings",
            )
            raise ValueError(
                f"setting {field.name!r} looks like a secret; plugins must not store secrets"
            )
        self._fields[field.name] = field
        self._values.setdefault(field.name, field.default)

    def names(self) -> tuple[str, ...]:
        return tuple(self._fields)

    def get(self, name: str) -> Any:
        if name not in self._fields:
            raise KeyError(f"undeclared plugin setting: {name}")
        return self._values.get(name, self._fields[name].default)

    def set(self, name: str, value: Any) -> None:
        field = self._fields.get(name)
        if field is None:
            raise KeyError(f"undeclared plugin setting: {name}")
        if _SECRET_FIELD_PATTERN.search(name):
            raise ValueError(f"setting {name!r} looks like a secret")
        if isinstance(value, str) and len(value.encode("utf-8")) > _SETTINGS_VALUE_MAX_BYTES:
            raise ValueError(f"setting {name!r} exceeds {_SETTINGS_VALUE_MAX_BYTES} bytes")
        self._values[name] = _validated_value(field, value)


def _validated_value(field: SettingField, value: Any) -> Any:
    """Type/range validation per ``SettingField``; raises ``ValueError``."""
    if field.type == "bool":
        if not isinstance(value, bool):
            raise ValueError(f"{field.name}: expected bool")
        return value
    if field.type == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{field.name}: expected int")
        checked: float = value
    elif field.type in {"float", "duration_s"}:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{field.name}: expected number")
        checked = float(value)
    elif field.type == "enum":
        if value not in field.choices:
            raise ValueError(f"{field.name}: expected one of {field.choices}")
        return value
    else:  # "str"
        if not isinstance(value, str):
            raise ValueError(f"{field.name}: expected str")
        return value
    if field.min is not None and checked < field.min:
        raise ValueError(f"{field.name}: below minimum {field.min}")
    if field.max is not None and checked > field.max:
        raise ValueError(f"{field.name}: above maximum {field.max}")
    return value


@dataclass(frozen=True, slots=True)
class _Subscription:
    """Handle returned by ``ctx.events.subscribe`` for the in-memory fallback."""

    cancel: Callable[[], None]

    def __call__(self) -> None:  # pragma: no cover - convenience
        self.cancel()


class HostPluginEvents:
    """``ctx.events``: subscribe to host events, publish only own namespace."""

    def __init__(
        self,
        plugin_id: str,
        *,
        bus: object | None = None,
        sink: DiagnosticSink | None = None,
    ) -> None:
        self._plugin_id = plugin_id
        self._bus = bus
        self._sink = sink or DiagnosticSink()
        self._local: dict[str, list[Callable[[Any], None]]] = {}

    @property
    def namespace(self) -> str:
        return f"plugin.{self._plugin_id}."

    def subscribe(self, kind: Any, handler: Callable[[Any], None]) -> Any:
        if self._bus is not None:
            return self._bus.subscribe(kind, handler)  # type: ignore[attr-defined]
        name = _kind_name(kind)
        handlers = self._local.setdefault(name, [])
        handlers.append(handler)

        def _cancel() -> None:
            if handler in handlers:
                handlers.remove(handler)

        return _Subscription(_cancel)

    def publish(self, event: Any) -> None:
        """Only ``plugin.<id>.*`` and ``PluginDiagnostic`` may be published."""
        name = _kind_name(event)
        owner = getattr(type(event), "__module__", "") if not isinstance(event, str) else ""
        own_module = f"bsp_plugin_{self._plugin_id}"
        allowed = (
            name.startswith(self.namespace)
            or name == "PluginDiagnostic"
            or owner.startswith(own_module)
        )
        if not allowed:
            raise ValueError(
                f"plugins may only publish under {self.namespace}* or PluginDiagnostic"
            )
        if self._bus is not None:
            self._bus.publish(event)  # type: ignore[attr-defined]
        for handler in tuple(self._local.get(name, ())):
            handler(event)


def _kind_name(kind: Any) -> str:
    if isinstance(kind, str):
        return kind
    if isinstance(kind, type):
        return kind.__name__
    return type(kind).__name__


class HostPluginContext:
    """Concrete :class:`~bucket_publisher.plugin_api.PluginContext`.

    One instance per plugin; the loader builds it on ``T-main``, hands it to
    ``activate`` and then closes the registry. Everything a plugin can reach is
    a narrow facade — no ``QApplication``, no ``CatalogStore``, no credential
    source (PLUGIN-CONTRACT section 6 "拿不到").
    """

    def __init__(
        self,
        *,
        manifest: PluginManifest | None,
        registry: ExtensionRegistry,
        sink: DiagnosticSink,
        app_version: str,
        api_version: int,
        paths: PluginPaths,
        translator: object | None = None,
        event_bus: object | None = None,
        clock: object | None = None,
    ) -> None:
        self._manifest = manifest
        self._registry = registry
        self._sink = sink
        self.plugin_id = registry.plugin_id
        self.app_version = app_version
        self.api_version = api_version
        self.paths = paths
        self.clock = clock
        self.log: PluginLogger = HostPluginLogger(self.plugin_id, sink)
        self.i18n: Translator = HostTranslator(self.plugin_id, translator)
        self.settings: PluginSettings = HostPluginSettings(self.plugin_id, sink=sink)
        self.events: PluginEvents = HostPluginEvents(self.plugin_id, bus=event_bus, sink=sink)

    # -- section 6 helpers ----------------------------------------------

    def redact(self, text: str) -> str:
        return redact(text)

    def declare_settings(self, fields: Iterable[SettingField]) -> None:
        """Host-side helper: install the descriptor's fields before ``activate``."""
        settings = self.settings
        if isinstance(settings, HostPluginSettings):
            for field in fields:
                settings.declare(field)

    def _register(self, point: ExtensionPoint, obj: Any) -> None:
        try:
            self._registry.register(point, obj)
        except ContractMismatch:
            raise
        except RegistrationClosedError:
            self._sink.emit(
                self.plugin_id,
                "error",
                Codes.REGISTRATION_CLOSED,
                params={"point": point.value},
                scope="activate",
            )
            raise

    # -- the eight registration methods (section 6) ----------------------

    def register_storage_backend(self, backend: Any) -> None:
        self._register(ExtensionPoint.STORAGE_BACKEND, backend)

    def register_source_provider(self, provider: Any) -> None:
        self._register(ExtensionPoint.SOURCE_PROVIDER, provider)

    def register_exporter(self, exporter: Any) -> None:
        self._register(ExtensionPoint.EXPORTER, exporter)

    def register_validator(self, validator: Any) -> None:
        self._register(ExtensionPoint.VALIDATOR, validator)

    def register_ui_page(self, page: Any) -> None:
        self._register(ExtensionPoint.UI_PAGE, page)

    def register_ui_action(self, action: Any) -> None:
        self._register(ExtensionPoint.UI_ACTION, action)

    def register_settings_section(self, section: Any) -> None:
        self._register(ExtensionPoint.SETTINGS_SECTION, section)

    def register_lifecycle(self, hooks: Any) -> None:
        self._register(ExtensionPoint.LIFECYCLE, hooks)


__all__ = [
    "ExtensionRegistry",
    "HostPluginContext",
    "HostPluginEvents",
    "HostPluginLogger",
    "HostPluginSettings",
    "HostTranslator",
    "RegisteredExtension",
    "derive_extension_id",
]
