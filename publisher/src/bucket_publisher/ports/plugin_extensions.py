"""Extension points of plugin API v1 (PLUGIN-CONTRACT sections 2 and 6).

This is the bottom half of the plugin contract. It imports ``domain`` and the
standard library only (ARCHITECTURE section 3), so every type here is Qt-free,
DB-free and file-system-free. ``bucket_publisher.plugin_api`` re-exports every
public name below and adds the one protocol that cannot live here — the
``storage_backend`` protocol, whose signatures mention ``ObjectStorage`` and
``StorageCapabilities`` from ``ports.object_storage`` (a port may not import a
sibling port; the layering test enforces that).

Frozen at ``PLUGIN_API_VERSION = 1``: names and signatures are part of the
public contract. Adding a member to an existing Protocol is a breaking change
for plugin authors; a new API version must be negotiated instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Callable, Literal, Mapping, Protocol, Sequence, runtime_checkable

from ..domain.models import MapEntry, ValidationIssue

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

PLUGIN_API_VERSION = 1
"""Integer, not a range: a plugin may claim ``1 <= api_version <= 1``."""


class ExtensionPoint(StrEnum):
    """The eight slots a plugin may fill (PLUGIN-CONTRACT section 2).

    The value is also the manifest ``capabilities`` token: a capability and an
    extension point are the same thing, spelled once.
    """

    STORAGE_BACKEND = "storage_backend"
    SOURCE_PROVIDER = "source_provider"
    EXPORTER = "exporter"
    VALIDATOR = "validator"
    UI_PAGE = "ui_page"
    UI_ACTION = "ui_action"
    SETTINGS_SECTION = "settings_section"
    LIFECYCLE = "lifecycle"


KNOWN_CAPABILITIES: frozenset[str] = frozenset(point.value for point in ExtensionPoint)
"""Everything a manifest may declare. Unknown capabilities fail closed."""

KNOWN_PERMISSIONS: frozenset[str] = frozenset({"network"})
"""Audit-only declarations; they never gate an extension point (section 3)."""


class DeactivateReason(StrEnum):
    """Why ``Plugin.deactivate`` was called (PLUGIN-CONTRACT section 2.1)."""

    SHUTDOWN = "shutdown"
    USER_DISABLED = "user_disabled"
    FAILURE = "failure"
    RELOAD = "reload"


class PluginState(StrEnum):
    """Lifecycle states from PLUGIN-CONTRACT section 5 (seven states)."""

    DISCOVERED = "discovered"
    VALIDATED = "validated"
    LOADED = "loaded"
    REGISTERED = "registered"
    ACTIVATED = "activated"
    DEACTIVATED = "deactivated"
    QUARANTINED = "quarantined"


# ``state.toml`` uses its own narrower vocabulary for why a plugin is disabled
# (PLUGIN-CONTRACT section 4). ``ok`` means "enabled, nothing wrong".
STATE_REASONS: frozenset[str] = frozenset(
    {"crash", "integrity", "manifest", "import", "user_disabled", "ok"}
)

# ---------------------------------------------------------------------------
# Capability descriptors: plain frozen data, never widgets
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class UiPageDescriptor:
    """Pure-data page descriptor; the widget factory is ``create_page``."""

    page_id: str
    title_key: str
    icon: str = ""
    order: int = 100
    requires_profile: bool = False


@dataclass(frozen=True, slots=True)
class UiActionDescriptor:
    """A menu/button action; ``menu`` is entries|upload|sources|settings|tools."""

    action_id: str
    title_key: str
    menu: str = "tools"
    order: int = 100
    requires_selection: bool = False


@dataclass(frozen=True, slots=True)
class SelectionSnapshot:
    """Frozen selection handed to ``invoke`` (never widget references)."""

    entry_ids: tuple[int, ...] = ()
    job_ids: tuple[str, ...] = ()


SettingType = Literal["bool", "int", "float", "str", "enum", "duration_s"]


@dataclass(frozen=True, slots=True)
class SettingField:
    """One declarative setting field; the host renders the widget (section 2.5).

    ``name`` is relative; the persisted key is exactly this name inside
    ``data_dir/plugins/<id>/config.toml``'s ``[settings]`` table.
    """

    name: str
    type: SettingType = "str"
    default: Any = None
    min: float | None = None
    max: float | None = None
    choices: tuple[str, ...] = ()
    label_key: str = ""
    help_key: str = ""
    advanced: bool = False


@dataclass(frozen=True, slots=True)
class SettingsSectionDescriptor:
    """One declarative settings block appended to the settings page."""

    section_id: str
    title_key: str = ""
    order: int = 100
    fields: tuple[SettingField, ...] = ()


@dataclass(frozen=True, slots=True)
class SourceDescriptor:
    """Static description of a source provider (no I/O, any thread)."""

    accepts: tuple[str, ...] = ()
    multi: bool = True
    remote: bool = False


@dataclass(frozen=True, slots=True)
class SourceHint:
    """What the host knows before scanning; ``scan`` may only ``stat``."""

    path: str = ""


@dataclass(frozen=True, slots=True)
class SourceRef:
    """One item discovered by ``scan``."""

    path: str = ""
    size: int = 0
    mtime_ns: int = 0


@dataclass(frozen=True, slots=True)
class FetchedFile:
    """Result of ``fetch``: where the bytes are and whether the host removes them."""

    path: str
    size: int = 0
    mtime_ns: int = 0
    cleanup: bool = False


@dataclass(frozen=True, slots=True)
class ScanResult:
    """Everything one ``scan`` pass found, plus per-item issues."""

    files: tuple[SourceRef, ...] = ()
    issues: tuple[ValidationIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class ExportOptions:
    """Options for one render; the host owns the atomic write."""

    profile_id: int | None = None
    format_id: str = "sync_map.toml"
    include_disabled: bool = False
    comment: str = ""


@dataclass(frozen=True, slots=True)
class ExportArtifact:
    """Rendered document bytes-as-text plus the digest of exactly those bytes."""

    text: str
    sha256: str
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ParseOutcome:
    """Parsed entries plus semantic issues (syntax errors are raised instead)."""

    entries: tuple[MapEntry, ...] = ()
    issues: tuple[ValidationIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class ValidateContext:
    """Read-only context for ``validator.validate`` (no I/O allowed)."""

    profile_id: int | None = None
    existing_keys: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class UiSnapshot:
    """Read-only projection a plugin page may render (UI-LAYER section 11)."""

    entry_counts: Mapping[str, int] = field(default_factory=dict)
    selected_entries: int = 0
    uploads_running: int = 0


@dataclass(frozen=True, slots=True)
class HostInfo:
    """Handed to ``LifecycleHooks.on_app_ready``; no widget, no service."""

    app_version: str
    api_version: int
    plugin_id: str


class CancelToken(Protocol):
    """Cooperative cancellation flag passed to worker-side callbacks."""

    def is_cancelled(self) -> bool: ...


class ProgressSink(Protocol):
    """Narrow progress callback for ``source_provider.fetch``."""

    def progress(self, done: int, total: int) -> None: ...


# ---------------------------------------------------------------------------
# The eight extension-point protocols
# ---------------------------------------------------------------------------


@runtime_checkable
class SourceProviderPlugin(Protocol):
    """Enumerate / fetch source files (PLUGIN-CONTRACT section 2.2)."""

    source_id: str
    display_name_key: str

    def describe(self) -> SourceDescriptor: ...

    def scan(self, hint: SourceHint, *, cancel: CancelToken) -> ScanResult: ...

    def fetch(
        self,
        ref: SourceRef,
        *,
        staging_dir: str,
        cancel: CancelToken,
        progress: ProgressSink,
    ) -> FetchedFile: ...


@runtime_checkable
class ExporterPlugin(Protocol):
    """Render / parse ``sync_map.toml``; never touches the file system."""

    exporter_id: str
    format_id: str
    mode: Literal["replace", "augment"]

    def render(self, entries: Sequence[MapEntry], *, options: ExportOptions) -> ExportArtifact: ...

    def parse(self, text: str, *, origin: str) -> ParseOutcome: ...


@runtime_checkable
class ValidatorPlugin(Protocol):
    """Append validation issues; synchronous, no I/O, no veto."""

    validator_id: str

    def validate(self, entry: MapEntry, ctx: ValidateContext) -> Sequence[ValidationIssue]: ...


@runtime_checkable
class UiPagePlugin(Protocol):
    """Descriptor + factory. ``create_page`` returns a QWidget at runtime only."""

    def page_descriptor(self) -> UiPageDescriptor: ...

    def create_page(self, host: UiPluginHost) -> object: ...


@runtime_checkable
class UiActionPlugin(Protocol):
    """Menu/button actions; ``invoke`` runs on T-main and must stay short."""

    def action_descriptors(self) -> Sequence[UiActionDescriptor]: ...

    def invoke(
        self,
        action_id: str,
        host: UiPluginHost,
        selection: SelectionSnapshot,
    ) -> None: ...


@runtime_checkable
class SettingsSectionPlugin(Protocol):
    """Declarative settings only; there is no ``create_widget`` escape hatch."""

    def settings_descriptor(self) -> SettingsSectionDescriptor: ...

    def on_settings_changed(self, changed: frozenset[str]) -> None: ...


@runtime_checkable
class LifecycleHooks(Protocol):
    """Optional host lifecycle hooks; all run on T-main and are optional."""

    def on_loaded(self) -> None: ...

    def on_app_ready(self, host: HostInfo) -> None: ...

    def on_shutdown(self, deadline_ms: int) -> None: ...


@runtime_checkable
class Plugin(Protocol):
    """The object ``manifest.entry`` points at (PLUGIN-CONTRACT section 2.1)."""

    manifest: PluginManifest

    def activate(self, ctx: PluginContext) -> None: ...

    def deactivate(self, reason: DeactivateReason) -> None: ...


# ---------------------------------------------------------------------------
# Manifest descriptor (parsed from ``plugin.toml [plugin]``)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PluginManifest:
    """Validated manifest, identical for builtin and on-disk plugins.

    ``entry_module``/``entry_attr`` are the two halves of the TOML field
    ``entry = "module:attribute"``. A manifest never carries its own digest;
    that lives in the ``plugin.sha256`` sidecar (section 3).
    """

    id: str
    name: str
    version: str
    api_version: int
    min_app_version: str
    entry_module: str
    entry_attr: str
    capabilities: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    locales: tuple[str, ...] = ()
    priority: int = 0
    description: str = ""
    description_key: str = ""

    @property
    def entry(self) -> str:
        """The original ``module:attribute`` spelling."""
        return f"{self.entry_module}:{self.entry_attr}"

    def declares(self, point: ExtensionPoint | str) -> bool:
        """True when the manifest declared the capability for ``point``."""
        return str(point) in self.capabilities


# ---------------------------------------------------------------------------
# The registry the host hands to ``activate`` (PLUGIN-CONTRACT section 6)
# ---------------------------------------------------------------------------


@runtime_checkable
class PluginLogger(Protocol):
    """Event-key logger; the host redacts every field before it is stored."""

    def info(self, event_key: str, **fields: Any) -> None: ...

    def warning(self, event_key: str, **fields: Any) -> None: ...

    def error(self, event_key: str, **fields: Any) -> None: ...


@runtime_checkable
class Translator(Protocol):
    """Same lookup chain as the host translator, prefix ``plugin.<id>.``."""

    def tr(self, key: str, default: str = "", **params: Any) -> str: ...


@runtime_checkable
class PluginSettings(Protocol):
    """Per-plugin settings; never the workspace DB, never ``config.toml``."""

    def get(self, name: str) -> Any: ...

    def set(self, name: str, value: Any) -> None: ...


@runtime_checkable
class PluginEvents(Protocol):
    """Subscribe to host events; publish only under ``plugin.<id>.``."""

    def subscribe(self, kind: Any, handler: Callable[[Any], None]) -> Any: ...

    def publish(self, event: Any) -> None: ...


@dataclass(frozen=True, slots=True)
class PluginPaths:
    """Read-only paths a plugin may use (all strings, no ``pathlib`` here)."""

    data_dir: str
    cache_dir: str
    plugin_dir: str | None = None


@runtime_checkable
class PluginContext(Protocol):
    """The single object ``activate`` receives; there is no second entry point.

    ``register_*`` is only valid while ``activate`` runs; afterwards the
    registry is closed and every call raises ``RegistrationClosedError``.
    """

    plugin_id: str
    app_version: str
    api_version: int
    log: PluginLogger
    i18n: Translator
    settings: PluginSettings
    events: PluginEvents
    paths: PluginPaths

    def redact(self, text: str) -> str: ...

    def register_storage_backend(self, backend: Any) -> None: ...

    def register_source_provider(self, provider: Any) -> None: ...

    def register_exporter(self, exporter: Any) -> None: ...

    def register_validator(self, validator: Any) -> None: ...

    def register_ui_page(self, page: Any) -> None: ...

    def register_ui_action(self, action: Any) -> None: ...

    def register_settings_section(self, section: Any) -> None: ...

    def register_lifecycle(self, hooks: Any) -> None: ...


@runtime_checkable
class UiPluginHost(Protocol):
    """Implemented once by ``ui/plugin_host.py`` (UI-LAYER section 11).

    Declared here as ``object``-typed members on purpose: ``plugin_api`` must
    not import PySide6, so Qt types are structural at runtime and ``object``
    statically.
    """

    current_locale: str
    style_namespace: str

    def tr(self, key: str, default: str = "", **params: Any) -> str: ...

    def snapshot(self) -> UiSnapshot: ...

    def selection(self) -> SelectionSnapshot: ...

    def run_background(
        self,
        fn: Callable[[], Any],
        *,
        on_success: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        name: str = "",
    ) -> CancelToken: ...

    def notify(self, level: str, key: str, **params: Any) -> None: ...

    def open_workspace_dir(self) -> None: ...

    def diagnostic(self, code: str, **fields: Any) -> None: ...
