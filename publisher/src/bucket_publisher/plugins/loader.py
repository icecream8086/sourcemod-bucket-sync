"""Plugin discovery and loading (PLUGIN-CONTRACT section 4).

Fixed pipeline, in this order, and every step is a hard gate:

0. read ``data_dir/plugins/state.toml``: an ``enabled = false`` plugin is
   skipped **without validating its digest and without importing it**;
1. read ``<plugin_dir>/plugin.toml`` and validate the manifest (``manifest.py``);
2. verify ``<plugin_dir>/plugin.sha256`` (``hash_plugin.py``);
3. AST-scan the plugin's ``.py`` files for the import-time hard rules
   (``import sqlite3``/``boto3``/host internals, module-level ``QWidget()``,
   threads/processes, any ``os.environ`` read — credentials must come from the
   host);
4. create the ``bsp_plugin_<id>`` package object **first** (``__path__ =
   [plugin_dir]``, registered in ``sys.modules``), then load the entry module
   with ``spec_from_file_location``. Sibling modules resolve through the package
   ``__path__`` with plain relative imports (``from . import helpers``);
   ``sys.path`` is never modified, so ``import helpers`` correctly fails.

Discovery order (section 4): ``builtin`` -> each ``$BSP_PLUGIN_PATH`` root ->
``<exe_dir>/plugins`` -> ``importlib.metadata`` entry points (development only).
The first occurrence of an id wins; a later one is quarantined with
``plugin.error.manifest.duplicate_id`` naming both sources.

Lifecycle hand-off: :meth:`PluginLoader.load` is the ``T-load`` half
(discover/validate/import, no plugin constructors); :meth:`PluginLoader.start`
is the ``T-main`` half (construct the entry object, ``activate``, close the
registry, mark ``registered`` then ``activated``). :meth:`PluginLoader.shutdown`
calls ``deactivate`` exactly once per activated plugin.

UI mounting is **stubbed on purpose**: the registry records ``ui_page`` /
``ui_action`` / ``settings_section`` objects and the loader reports them in its
records, but nothing constructs a ``QWidget`` here (no PySide6 import in this
module or in any plugin host module).
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import os
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Mapping, Sequence

from ..constants import APP_VERSION, PLUGIN_API_VERSION
from ..plugin_api import (
    ContractMismatch,
    DeactivateReason,
    ExtensionPoint,
    HostInfo,
    PluginManifest,
    PluginPaths,
    PluginState,
    RegistrationClosedError,
)
from .breaker import Breaker, GuardedInvoker
from .diagnostics import Codes, DiagnosticSink, PluginDiagnostic
from .hash_plugin import IntegrityReport, verify_plugin
from .manifest import MANIFEST_FILE_NAME, load_manifest_file, read_manifest_table
from .registry import ExtensionRegistry, HostPluginContext
from .state_store import StateSnapshot, StateStore

PluginSource = Literal["builtin", "disk", "entry-point"]

BUILTIN_GROUP = "bucket_publisher.plugins"
PATH_ENV_VAR = "BSP_PLUGIN_PATH"
PACKAGE_PREFIX = "bsp_plugin_"
MANIFEST_NAME = MANIFEST_FILE_NAME
#: Cumulative budget handed to ``on_shutdown`` (section 2.5). The host stops
#: waiting after this and only records a diagnostic: Python cannot kill a thread.
SHUTDOWN_DEADLINE_MS = 500

#: Host-executed AST gate (PLUGIN-CONTRACT sections 2.1, 6 and 12).
FORBIDDEN_IMPORTS: dict[str, str] = {
    "sqlite3": Codes.CONTRACT_MISMATCH,
    "boto3": Codes.CONTRACT_MISMATCH,
    "botocore": Codes.CONTRACT_MISMATCH,
    "bucket_publisher.application": Codes.CONTRACT_MISMATCH,
    "bucket_publisher.infrastructure": Codes.CONTRACT_MISMATCH,
    "bucket_publisher.ui": Codes.CONTRACT_MISMATCH,
}
#: Called at module import time -> wrong thread QObject / unmanageable threads.
FORBIDDEN_IMPORT_TIME_CALLS: frozenset[str] = frozenset(
    {"QWidget", "QApplication", "QPixmap", "QDialog", "Thread", "Process", "Popen"}
)
#: Module-level attribute calls that start a thread/process.
FORBIDDEN_IMPORT_TIME_MODULES: frozenset[str] = frozenset({"threading", "subprocess", "multiprocessing"})


def default_plugin_root() -> Path:
    """``<exe_dir>/plugins`` via the single path helper (section 4).

    Imported lazily so that importing the loaders never pulls in the rest of
    ``infrastructure``: ``paths.py`` is the only sanctioned adapter import in
    this package (PLUGIN-CONTRACT section 4 names it the single source of truth
    for ``exe_dir``).
    """
    from ..infrastructure.packaging import paths  # noqa: PLC0415 - lazy on purpose

    return paths.plugins_dir()


def plugin_roots_from_env(env: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    """``$BSP_PLUGIN_PATH`` roots, ``os.pathsep``-separated, empty segments skipped."""
    source = os.environ if env is None else env
    raw = source.get(PATH_ENV_VAR, "") or ""
    roots: list[Path] = []
    for chunk in raw.split(os.pathsep):
        if not chunk.strip():
            continue
        roots.append(Path(chunk))
    return tuple(roots)


@dataclass(frozen=True, slots=True)
class PluginCandidate:
    """One discovered plugin *before* manifest/integrity checks."""

    plugin_id: str
    source: PluginSource
    order: int
    path: Path | None = None
    manifest: PluginManifest | None = None
    builtin_module: str | None = None
    builtin_attr: str = "plugin"
    entry_point: Any | None = None

    @property
    def display_path(self) -> str:
        return str(self.path) if self.path is not None else (self.builtin_module or "")


@dataclass(frozen=True, slots=True)
class PluginRecord:
    """The host's view of one plugin after the pipeline reached a state."""

    plugin_id: str
    state: PluginState
    source: PluginSource
    path: str | None = None
    manifest: PluginManifest | None = None
    version: str = ""
    reason: str = "ok"
    detail: str = ""
    order: int = 0
    entry_module: Any | None = None
    entry_object: Any | None = None
    registry: ExtensionRegistry | None = None
    diagnostics: tuple[PluginDiagnostic, ...] = ()

    @property
    def loaded(self) -> bool:
        return self.state in {
            PluginState.LOADED,
            PluginState.REGISTERED,
            PluginState.ACTIVATED,
            PluginState.DEACTIVATED,
        }

    @property
    def activated(self) -> bool:
        return self.state in {PluginState.ACTIVATED, PluginState.DEACTIVATED}


@dataclass(frozen=True, slots=True)
class LoadReport:
    """Immutable result of one ``load()``/``start()`` pass."""

    plugins: tuple[PluginRecord, ...] = ()
    diagnostics: tuple[PluginDiagnostic, ...] = ()

    def get(self, plugin_id: str) -> PluginRecord | None:
        for record in self.plugins:
            if record.plugin_id == plugin_id:
                return record
        return None

    def by_state(self, state: PluginState) -> tuple[PluginRecord, ...]:
        return tuple(record for record in self.plugins if record.state == state)

    @property
    def activated(self) -> tuple[PluginRecord, ...]:
        return self.by_state(PluginState.ACTIVATED)

    @property
    def quarantined(self) -> tuple[PluginRecord, ...]:
        return self.by_state(PluginState.QUARANTINED)

    def codes(self) -> tuple[str, ...]:
        return tuple(diagnostic.code for diagnostic in self.diagnostics)


# ---------------------------------------------------------------------------
# AST gate (import-time hard rules)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SourceViolation:
    """One import-time contract violation found by :func:`scan_module_source`."""

    code: str
    path: str
    detail: str
    lineno: int = 0


def _module_names(tree: ast.AST) -> Iterable[tuple[str, int]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative import inside the plugin package
                continue
            if node.module:
                yield node.module, node.lineno


def _called_name(node: ast.Call) -> tuple[str, str]:
    """``(module_or_empty, function_name)`` for ``threading.Thread(...)`` etc."""
    func = node.func
    if isinstance(func, ast.Name):
        return "", func.id
    if isinstance(func, ast.Attribute):
        module = ""
        value = func.value
        if isinstance(value, ast.Name):
            module = value.id
        elif isinstance(value, ast.Attribute):
            module = value.attr
        return module, func.attr
    return "", ""


def scan_import_time_statements(
    tree: ast.Module, path: str
) -> list[SourceViolation]:
    """Walk module-level statements only (never inside def/class/lambda)."""
    violations: list[SourceViolation] = []
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        for node in ast.walk(statement):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(node, ast.Call):
                module, name = _called_name(node)
                if name in FORBIDDEN_IMPORT_TIME_CALLS or (
                    module in FORBIDDEN_IMPORT_TIME_MODULES
                ):
                    violations.append(
                        SourceViolation(
                            Codes.IMPORT_SIDE_EFFECT,
                            path,
                            f"module-level call {module + '.' if module else ''}{name}()",
                            getattr(node, "lineno", 0),
                        )
                    )
    return violations


def _scan_environment_access(tree: ast.AST, path: str) -> list[SourceViolation]:
    """Any ``os.environ`` access is a credential-bypass attempt (section 9.2).

    Credentials are resolved by the host and passed as parameters; a plugin
    that reads the environment is trying to obtain them behind the host's back,
    which is the one thing the contract calls a hard failure.
    """
    violations: list[SourceViolation] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "environ"
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
        ):
            violations.append(
                SourceViolation(
                    Codes.CREDENTIAL_BYPASS,
                    path,
                    "reads os.environ (credentials must come from the host)",
                    getattr(node, "lineno", 0),
                )
            )
    return violations


def scan_module_source(path: str | Path) -> tuple[SourceViolation, ...]:
    """AST-scan one ``.py`` file for the import-time hard rules; never raises."""
    file_path = Path(path)
    relative = file_path.name
    try:
        source = file_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:  # pragma: no cover - unreadable file
        return (SourceViolation(Codes.IMPORT_FAILED, relative, type(exc).__name__),)
    try:
        tree = ast.parse(source, filename=str(file_path))
    except SyntaxError as exc:  # pragma: no cover - import would fail anyway
        return (
            SourceViolation(
                Codes.IMPORT_FAILED, relative, f"syntax_error:{exc.lineno}", exc.lineno or 0
            ),
        )
    violations: list[SourceViolation] = []
    for module, lineno in _module_names(tree):
        for forbidden, code in FORBIDDEN_IMPORTS.items():
            if module == forbidden or module.startswith(forbidden + "."):
                violations.append(
                    SourceViolation(code, relative, f"forbidden import {module}", lineno)
                )
    violations.extend(scan_import_time_statements(tree, relative))
    violations.extend(_scan_environment_access(tree, relative))
    return tuple(violations)


def scan_plugin_sources(plugin_dir: str | Path) -> tuple[SourceViolation, ...]:
    """Scan every covered ``.py`` in a plugin directory (deterministic order)."""
    from .hash_plugin import python_files

    root = Path(plugin_dir)
    found: list[SourceViolation] = []
    for relative in python_files(root):
        found.extend(scan_module_source(root / relative))
    return tuple(found)


# ---------------------------------------------------------------------------
# The loader
# ---------------------------------------------------------------------------


@dataclass
class _Discovered:
    candidate: PluginCandidate
    plugin_id: str = ""
    state: PluginState = PluginState.DISCOVERED
    reason: str = "ok"
    detail: str = ""
    manifest: PluginManifest | None = None
    integrity: IntegrityReport | None = None
    module: types.ModuleType | None = None
    entry_object: Any | None = None
    registry: ExtensionRegistry | None = None
    diagnostics: list[PluginDiagnostic] = field(default_factory=list)


class PluginLoader:
    """Discovers, validates, imports, constructs and activates plugins."""

    def __init__(
        self,
        *,
        data_dir: str | Path,
        plugin_root: str | Path | None = None,
        extra_roots: Sequence[str | Path] = (),
        use_env_roots: bool = True,
        builtin_specs: Sequence[Any] = (),
        app_version: str = APP_VERSION,
        api_version: int = PLUGIN_API_VERSION,
        sink: DiagnosticSink | None = None,
        state_store: StateStore | None = None,
        discover_entry_points: bool = False,
        entry_points: Callable[[], Iterable[Any]] | None = None,
        translator: object | None = None,
        event_bus: object | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._data_dir = Path(data_dir)
        self._sink = sink or DiagnosticSink(clock=clock)
        self._state_store = state_store or StateStore.for_data_dir(
            self._data_dir, sink=self._sink, clock=clock
        )
        # One sink for the whole host run: a caller-supplied store must report
        # into the loader's diagnostics, not into a private one.
        self._state_store.bind_sink(self._sink)
        self._plugin_root = (
            Path(plugin_root) if plugin_root is not None else None
        )
        self._extra_roots = tuple(Path(root) for root in extra_roots)
        self._use_env_roots = use_env_roots
        self._builtin_specs = tuple(builtin_specs)
        self._app_version = app_version
        self._api_version = api_version
        self._discover_entry_points = discover_entry_points
        self._entry_points = entry_points
        self._translator = translator
        self._event_bus = event_bus
        self.breaker = Breaker(clock=clock)
        self.invoker = GuardedInvoker(
            self.breaker, self._sink, clock=clock, on_trip=self._on_breaker_trip
        )
        self._records: list[_Discovered] = []
        self._snapshot: StateSnapshot | None = None
        self._started = False
        self._shutdown_done = False

    # -- public properties -----------------------------------------------

    @property
    def diagnostic_sink(self) -> DiagnosticSink:
        return self._sink

    @property
    def state_store(self) -> StateStore:
        return self._state_store

    @property
    def state_snapshot(self) -> StateSnapshot:
        if self._snapshot is None:
            self._snapshot = self._state_store.load()
        return self._snapshot

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    def plugin_root(self) -> Path:
        if self._plugin_root is not None:
            return self._plugin_root
        return default_plugin_root()

    # -- step 0..3: discovery + validation + import ----------------------

    def discover(self) -> tuple[PluginCandidate, ...]:
        """Everything findable, in precedence order (first occurrence wins)."""
        candidates: list[PluginCandidate] = []
        order = 0
        for spec in self._builtin_specs:
            candidates.append(
                PluginCandidate(
                    plugin_id=spec.plugin_id,
                    source="builtin",
                    order=order,
                    manifest=spec.manifest,
                    builtin_module=spec.module,
                    builtin_attr=spec.entry_attr,
                )
            )
            order += 1
        seen_ids = {candidate.plugin_id for candidate in candidates}
        roots: list[Path] = []
        if self._use_env_roots:
            roots.extend(plugin_roots_from_env())
        roots.extend(self._extra_roots)
        roots.append(self.plugin_root())
        for root in roots:
            if not root.is_dir():
                self._sink.emit(
                    "host",
                    "info",
                    Codes.DISCOVERY_ROOT_MISSING,
                    params={"root": str(root)},
                    scope="discover",
                )
                continue
            for directory in sorted(root.iterdir(), key=lambda p: p.name.encode("utf-8")):
                if not directory.is_dir():
                    continue
                if not (directory / MANIFEST_NAME).is_file():
                    continue
                raw_table = read_manifest_table(directory / MANIFEST_NAME)
                raw_id = raw_table.get("id")
                plugin_id = (
                    raw_id if isinstance(raw_id, str) and raw_id else directory.name
                )
                candidates.append(
                    PluginCandidate(
                        plugin_id=plugin_id,
                        source="disk",
                        order=order,
                        path=directory,
                    )
                )
                order += 1
        for point in self._iter_entry_points():
            candidates.append(
                PluginCandidate(
                    plugin_id=getattr(point, "name", "dev"),
                    source="entry-point",
                    order=order,
                    entry_point=point,
                )
            )
            order += 1
        # First occurrence of an id wins; later ones are reported, not merged.
        first: dict[str, PluginCandidate] = {}
        ordered: list[PluginCandidate] = []
        for candidate in candidates:
            if candidate.plugin_id in first:
                ordered.append(candidate)
                continue
            first[candidate.plugin_id] = candidate
            ordered.append(candidate)
        return tuple(ordered)

    def _iter_entry_points(self) -> tuple[Any, ...]:
        if not self._discover_entry_points and self._entry_points is None:
            return ()
        if self._entry_points is not None:
            try:
                return tuple(self._entry_points())
            except Exception:  # pragma: no cover - dev-only best effort
                return ()
        try:
            from importlib import metadata

            selected = metadata.entry_points(group=BUILTIN_GROUP)
        except Exception:  # pragma: no cover - old/odd metadata backends
            return ()
        return tuple(selected)

    def load(self) -> LoadReport:
        """Run the ``T-load`` pipeline (discovery -> validate -> import)."""
        self._records = []
        self._snapshot = self._state_store.load()
        seen: dict[str, str] = {}
        for candidate in self.discover():
            record = self._load_candidate(candidate, seen)
            self._records.append(record)
        return self._report()

    def _load_candidate(
        self,
        candidate: PluginCandidate,
        seen: dict[str, tuple[str, str]],
    ) -> _Discovered:
        discovered = _Discovered(candidate=candidate, plugin_id=candidate.plugin_id)
        # On-disk plugins learn their id from ``plugin.toml`` (the directory name
        # is only a convention), so their duplicate/state checks live in
        # ``_load_disk`` and still happen before the digest check and the import.
        if candidate.source == "disk":
            return self._load_disk(discovered, seen)
        source_label = candidate.display_path
        version = candidate.manifest.version if candidate.manifest is not None else ""
        if self._quarantine_duplicate(
            discovered, candidate.plugin_id, source_label, version, seen
        ):
            return discovered
        if self._quarantine_disabled(discovered, candidate.plugin_id, source_label):
            return discovered
        if candidate.source == "entry-point":
            return self._load_entry_point(discovered)
        return self._load_builtin(discovered)

    def _quarantine_duplicate(
        self,
        discovered: _Discovered,
        plugin_id: str,
        source_label: str,
        version: str,
        seen: dict[str, tuple[str, str]],
    ) -> bool:
        """First (higher precedence) occurrence wins; later ones are quarantined."""
        if plugin_id in seen:
            first_source, first_version = seen[plugin_id]
            discovered.state = PluginState.QUARANTINED
            discovered.reason = "manifest"
            discovered.detail = Codes.MANIFEST_DUPLICATE_ID
            discovered.diagnostics.append(
                self._sink.emit(
                    plugin_id,
                    "error",
                    Codes.MANIFEST_DUPLICATE_ID,
                    params={
                        "first": first_source,
                        "first_version": first_version,
                        "second": source_label,
                        "second_version": version,
                    },
                    scope="discover",
                )
            )
            return True
        seen[plugin_id] = (source_label, version)
        return False

    def _quarantine_disabled(
        self, discovered: _Discovered, plugin_id: str, source_label: str
    ) -> bool:
        """Step 0: ``state.toml``. Disabled means no digest check and no import."""
        if self.state_snapshot.is_enabled(plugin_id):
            return False
        discovered.state = PluginState.QUARANTINED
        discovered.reason = "user_disabled"
        discovered.detail = Codes.DISABLED_SKIPPED
        discovered.diagnostics.append(
            self._sink.emit(
                plugin_id,
                "info",
                Codes.DISABLED_SKIPPED,
                params={"source": source_label},
                scope="discover",
            )
        )
        return True

    def _load_builtin(self, discovered: _Discovered) -> _Discovered:
        candidate = discovered.candidate
        assert candidate.manifest is not None
        discovered.manifest = candidate.manifest
        discovered.state = PluginState.VALIDATED
        module_name = candidate.builtin_module or ""
        try:
            module = importlib.import_module(module_name)
        except BaseException as exc:  # noqa: BLE001 - import must never escape
            return self._quarantine_import(discovered, exc)
        discovered.module = module
        discovered.state = PluginState.LOADED
        return discovered

    def _load_entry_point(self, discovered: _Discovered) -> _Discovered:
        """Development-only: no manifest, no digest, UI labels it ``dev``."""
        candidate = discovered.candidate
        point = candidate.entry_point
        discovered.diagnostics.append(
            self._sink.emit(
                candidate.plugin_id,
                "info",
                Codes.ENTRY_POINT_DEV,
                params={"name": candidate.plugin_id},
                scope="discover",
            )
        )
        try:
            loaded = point.load() if hasattr(point, "load") else point
        except BaseException as exc:  # noqa: BLE001
            return self._quarantine_import(discovered, exc)
        discovered.entry_object = loaded
        discovered.state = PluginState.LOADED
        return discovered

    def _load_disk(
        self, discovered: _Discovered, seen: dict[str, tuple[str, str]]
    ) -> _Discovered:
        candidate = discovered.candidate
        directory = candidate.path
        assert directory is not None
        source_label = str(directory)

        # Learn the id from ``plugin.toml`` without importing anything. The
        # directory name is only a convention (``<exe_dir>/plugins/<id>/``), and
        # step 0 must run against the manifest id: otherwise a disabled plugin
        # whose folder was renamed would still be imported.
        raw_table = read_manifest_table(directory / MANIFEST_NAME)
        raw_id = raw_table.get("id")
        raw_version = raw_table.get("version")
        effective_id = raw_id if isinstance(raw_id, str) and raw_id else candidate.plugin_id
        declared_version = raw_version if isinstance(raw_version, str) else ""
        discovered.plugin_id = effective_id

        if self._quarantine_duplicate(
            discovered, effective_id, source_label, declared_version, seen
        ):
            return discovered
        if self._quarantine_disabled(discovered, effective_id, source_label):
            return discovered

        # Step 1: manifest.
        manifest_result = load_manifest_file(
            directory / MANIFEST_NAME, sink=self._sink, app_version=self._app_version
        )
        discovered.diagnostics.extend(manifest_result.diagnostics)
        if not manifest_result.ok or manifest_result.manifest is None:
            discovered.state = PluginState.QUARANTINED
            discovered.reason = "manifest"
            discovered.detail = manifest_result.first_code or Codes.MANIFEST_BAD_TOML
            return discovered
        discovered.manifest = manifest_result.manifest
        discovered.state = PluginState.VALIDATED

        # Step 2: plugin.sha256.
        integrity = verify_plugin(directory)
        discovered.integrity = integrity
        if not integrity.ok:
            discovered.state = PluginState.QUARANTINED
            discovered.reason = "integrity"
            discovered.detail = integrity.detail or Codes.INTEGRITY
            discovered.diagnostics.append(
                self._sink.emit(
                    discovered.manifest.id,
                    "error",
                    Codes.INTEGRITY,
                    params={"detail": integrity.detail},
                    scope="integrity",
                )
            )
            return discovered

        # Step 3: import-time AST gate (before import, per section 2.1).
        violations = scan_plugin_sources(directory)
        if violations:
            first = violations[0]
            discovered.state = PluginState.QUARANTINED
            discovered.reason = "import" if first.code == Codes.IMPORT_FAILED else "manifest"
            discovered.detail = first.code
            for violation in violations:
                discovered.diagnostics.append(
                    self._sink.emit(
                        discovered.manifest.id,
                        "error",
                        violation.code,
                        params={"file": violation.path, "detail": violation.detail},
                        scope="import",
                    )
                )
            return discovered

        # Step 4: package object first, then the entry module.
        try:
            module = self._import_plugin_module(directory, discovered.manifest)
        except BaseException as exc:  # noqa: BLE001 - a plugin may raise anything
            return self._quarantine_import(discovered, exc)
        discovered.module = module
        discovered.state = PluginState.LOADED
        return discovered

    def _import_plugin_module(
        self, directory: Path, manifest: PluginManifest
    ) -> types.ModuleType:
        """Create ``bsp_plugin_<id>`` with ``__path__``, then exec the entry.

        The package name is ``bsp_plugin_<id>`` and plugin ids always contain
        dots (reverse-domain). Python's import machinery walks the *ancestor*
        chain of a dotted module name, so every prefix must exist in
        ``sys.modules`` as well; otherwise ``from . import helpers`` raises
        ``ModuleNotFoundError: No module named 'bsp_plugin_com'``. The ancestors
        are empty packages (``__path__ = []``) — real submodule lookups start at
        the leaf package, whose ``__path__`` is exactly ``[plugin_dir]``.
        """
        package_name = f"{PACKAGE_PREFIX}{manifest.id}"
        created: list[str] = []
        parts = package_name.split(".")
        for index in range(1, len(parts)):
            ancestor = ".".join(parts[:index])
            if ancestor in sys.modules:
                continue
            parent = types.ModuleType(ancestor)
            parent.__path__ = []  # type: ignore[attr-defined]
            parent.__package__ = ancestor
            sys.modules[ancestor] = parent
            created.append(ancestor)
        package = types.ModuleType(package_name)
        package.__path__ = [str(directory)]  # type: ignore[attr-defined]
        package.__package__ = package_name
        package.__file__ = str(directory)
        sys.modules[package_name] = package
        created.append(package_name)
        entry_module = manifest.entry_module
        module_name = f"{package_name}.{entry_module}"
        target = directory.joinpath(*entry_module.split(".")).with_suffix(".py")
        try:
            if "." not in entry_module:
                spec = importlib.util.spec_from_file_location(module_name, target)
                if spec is None or spec.loader is None:  # pragma: no cover - defensive
                    raise ImportError(f"cannot load spec for {target.name}")
                module = importlib.util.module_from_spec(spec)
                sys.modules[module_name] = module
                created.append(module_name)
                spec.loader.exec_module(module)
            else:
                # Dotted entry modules need real parent packages; let the normal
                # finder resolve them through ``package.__path__``.
                module = importlib.import_module(module_name)
                created.append(module_name)
        except BaseException:
            for name in sorted(
                (
                    name
                    for name in sys.modules
                    if name == package_name
                    or name.startswith(package_name + ".")
                    or name in created
                ),
                key=len,
                reverse=True,
            ):
                sys.modules.pop(name, None)
            raise
        return module

    def _quarantine_import(self, discovered: _Discovered, exc: BaseException) -> _Discovered:
        plugin_id = (
            discovered.manifest.id
            if discovered.manifest is not None
            else discovered.candidate.plugin_id
        )
        discovered.state = PluginState.QUARANTINED
        discovered.reason = "import"
        discovered.detail = Codes.IMPORT_FAILED
        discovered.diagnostics.append(
            self._sink.emit_exception(
                plugin_id, Codes.IMPORT_FAILED, exc, scope="import"
            )
        )
        return discovered

    # -- step 4: T-main construction + activation ------------------------

    def start(self, *, activate: bool = True) -> LoadReport:
        """Construct entry objects and call ``activate`` (the ``T-main`` half).

        With ``activate=False`` the pipeline stops at ``registered`` so callers
        (and tests) can observe the intermediate state before
        :meth:`activate_all` marks everything ``activated`` after ``on_app_ready``.
        """
        if not self._records:
            self.load()
        for record in self._records:
            if record.state != PluginState.LOADED:
                continue
            self._activate(record)
        self._started = True
        if activate:
            self.activate_all()
        return self._report()

    def activate_all(self) -> LoadReport:
        """``on_app_ready``-time transition: ``registered`` -> ``activated``."""
        for record in self._records:
            if record.state != PluginState.REGISTERED:
                continue
            plugin_id = _plugin_id_of(record)
            record.state = PluginState.ACTIVATED
            self._call_hook(record, "on_app_ready", plugin_id)
        return self._report()

    def _activate(self, record: _Discovered) -> None:
        candidate = record.candidate
        manifest = record.manifest
        plugin_id = manifest.id if manifest is not None else candidate.plugin_id

        if candidate.source == "entry-point":
            entry_object = record.entry_object
        else:
            module = record.module
            if module is None:  # pragma: no cover - guarded by state
                return
            try:
                entry_object = getattr(module, manifest.entry_attr) if manifest else None
            except AttributeError as exc:
                entry_object = None
                record.diagnostics.append(
                    self._sink.emit_exception(
                        plugin_id, Codes.IMPORT_FAILED, exc, scope="activate"
                    )
                )
            if isinstance(entry_object, type):
                try:
                    entry_object = entry_object()
                except BaseException as exc:  # noqa: BLE001
                    self._quarantine_activate(record, exc, manifest, plugin_id)
                    return
        if entry_object is None:
            record.state = PluginState.QUARANTINED
            record.reason = "import"
            record.detail = Codes.IMPORT_FAILED
            record.diagnostics.append(
                self._sink.emit(
                    plugin_id,
                    "error",
                    Codes.IMPORT_FAILED,
                    params={"detail": "entry_object_missing"},
                    scope="activate",
                )
            )
            return
        record.entry_object = entry_object

        plugin_manifest = manifest
        if plugin_manifest is not None:
            declared = getattr(entry_object, "manifest", None)
            declared_id = getattr(declared, "id", None)
            if isinstance(declared_id, str) and declared_id != plugin_manifest.id:
                record.state = PluginState.QUARANTINED
                record.reason = "manifest"
                record.detail = Codes.MANIFEST_MISMATCH
                record.diagnostics.append(
                    self._sink.emit(
                        plugin_id,
                        "error",
                        Codes.MANIFEST_MISMATCH,
                        params={"declared": declared_id, "manifest": plugin_manifest.id},
                        scope="activate",
                    )
                )
                return

        registry = ExtensionRegistry(plugin_manifest, plugin_id=plugin_id)
        record.registry = registry
        context = HostPluginContext(
            manifest=plugin_manifest,
            registry=registry,
            sink=self._sink,
            app_version=self._app_version,
            api_version=self._api_version,
            paths=PluginPaths(
                data_dir=str(self._data_dir),
                cache_dir=str(self._data_dir / "cache"),
                plugin_dir=str(candidate.path) if candidate.path is not None else None,
            ),
            translator=self._translator,
            event_bus=self._event_bus,
        )
        self._install_settings(context, entry_object)

        try:
            activate = getattr(entry_object, "activate", None)
            if callable(activate):
                activate(context)
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:  # noqa: BLE001
            self._quarantine_activate(record, exc, plugin_manifest, plugin_id)
            return
        finally:
            registry.close()

        missing = registry.missing_declared()
        if missing:
            record.state = PluginState.QUARANTINED
            record.reason = "manifest"
            record.detail = Codes.CONTRACT_MISMATCH
            for point in missing:
                record.diagnostics.append(
                    self._sink.emit(
                        plugin_id,
                        "error",
                        Codes.CONTRACT_MISMATCH,
                        params={"point": point.value, "reason": "declared_not_registered"},
                        scope="activate",
                    )
                )
            return

        record.state = PluginState.REGISTERED
        self._call_hook(record, "on_loaded", plugin_id)

    def _install_settings(self, context: HostPluginContext, entry_object: Any) -> None:
        """Install the declared settings fields before ``activate`` (section 2.5)."""
        descriptor_getter = getattr(entry_object, "settings_descriptor", None)
        if not callable(descriptor_getter):
            return
        try:
            descriptor = descriptor_getter()
            fields = getattr(descriptor, "fields", ())
            context.declare_settings(fields)
        except BaseException as exc:  # noqa: BLE001 - declaration is plugin code
            self._sink.emit_exception(
                context.plugin_id, Codes.CONTRACT_MISMATCH, exc, scope="settings"
            )

    def _quarantine_activate(
        self,
        record: _Discovered,
        exc: BaseException,
        manifest: PluginManifest | None,
        plugin_id: str,
    ) -> None:
        record.state = PluginState.QUARANTINED
        record.reason = "manifest" if isinstance(exc, ContractMismatch) else "import"
        record.detail = (
            Codes.CONTRACT_MISMATCH
            if isinstance(exc, ContractMismatch)
            else Codes.ACTIVATE_FAILED
        )
        if isinstance(exc, ContractMismatch):
            record.diagnostics.append(
                self._sink.emit(
                    plugin_id,
                    "error",
                    Codes.CONTRACT_MISMATCH,
                    params={"point": exc.point, "reason": "registered_not_declared"},
                    scope="activate",
                )
            )
        elif isinstance(exc, RegistrationClosedError):
            record.diagnostics.append(
                self._sink.emit(
                    plugin_id, "error", Codes.REGISTRATION_CLOSED, scope="activate"
                )
            )
        else:
            state = self.breaker.record_failure(plugin_id, "activate", exc)
            record.diagnostics.append(
                self._sink.emit_exception(
                    plugin_id, Codes.ACTIVATE_FAILED, exc, scope="activate"
                )
            )
            self._maybe_trip_on_activate(plugin_id, state)

    def _maybe_trip_on_activate(self, plugin_id: str, state: Any) -> None:
        if getattr(state, "tripped", False):
            self._on_breaker_trip(state)

    def _call_hook(
        self, record: _Discovered, hook: str, plugin_id: str, *args: Any
    ) -> None:
        entry_object = record.entry_object
        hooks = None
        if record.registry is not None:
            lifecycle = record.registry.entries(ExtensionPoint.LIFECYCLE)
            hooks = lifecycle[0].obj if lifecycle else None
        target = hooks if hooks is not None else entry_object
        method = getattr(target, hook, None)
        if not callable(method):
            return
        if hook == "on_app_ready" and not args:
            args = (
                HostInfo(
                    app_version=self._app_version,
                    api_version=self._api_version,
                    plugin_id=plugin_id,
                ),
            )
        self.invoker.invoke(plugin_id, hook, hook, method, *args)

    # -- runtime guard ---------------------------------------------------

    def invoke(
        self,
        plugin_id: str,
        kind: Any,
        scope: str,
        fn: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any | None:
        """Run one plugin callback through the breaker (section 7.3)."""
        return self.invoker.invoke(plugin_id, kind, scope, fn, *args, **kwargs)

    def _on_breaker_trip(self, state: Any) -> None:
        """Persist ``reason="crash"``; the running plugin is already quarantined."""
        plugin_id = state.plugin_id
        try:
            self._state_store.set_enabled(
                plugin_id,
                False,
                reason="crash",
                failure_count=state.failure_count,
                last_error=state.last_error or Codes.BREAKER_TRIPPED,
            )
        except OSError:  # pragma: no cover - disk full / locked file
            self._sink.emit(
                plugin_id, "error", Codes.STATE_CORRUPT, params={"detail": "write_failed"}
            )
        for record in self._records:
            if record.candidate.plugin_id == plugin_id or (
                record.manifest is not None and record.manifest.id == plugin_id
            ):
                record.state = PluginState.QUARANTINED
                record.reason = "crash"
                record.detail = Codes.BREAKER_TRIPPED

    def enable(self, plugin_id: str) -> None:
        """Manual re-enable from the diagnostics page: no restart (section 7.2).

        Clears ``failure_count`` and the run-time trip, then reactivates the
        already-imported plugin object with a fresh registry. If activation
        raises again the plugin is quarantined again and counted by the breaker.
        """
        self._state_store.enable(plugin_id)
        self.breaker.reset(plugin_id)
        self._snapshot = None
        self._sink.emit(plugin_id, "ok", Codes.PLUGIN_ENABLED, scope="enable")
        for record in self._records:
            if _plugin_id_of(record) != plugin_id:
                continue
            if record.state != PluginState.QUARANTINED:
                continue
            if record.module is None and record.candidate.source != "entry-point":
                continue  # nothing was imported: only a restart can help
            record.state = PluginState.LOADED
            self._activate(record)
            if record.state == PluginState.REGISTERED:
                record.state = PluginState.ACTIVATED
                self._call_hook(record, "on_app_ready", plugin_id)

    def disable(self, plugin_id: str) -> None:
        """User disable; effective on the next start, runtime copy stops now."""
        self._state_store.set_enabled(plugin_id, False, reason="user_disabled")
        self._snapshot = None
        self.deactivate(plugin_id, DeactivateReason.USER_DISABLED)

    # -- teardown --------------------------------------------------------

    def shutdown(self) -> None:
        """``deactivate(SHUTDOWN)`` then ``on_shutdown`` once per plugin (7.1)."""
        if self._shutdown_done:
            return
        self._shutdown_done = True
        for record in self._records:
            if record.state != PluginState.ACTIVATED:
                continue
            entry_object = record.entry_object
            plugin_id = _plugin_id_of(record)
            deactivate = getattr(entry_object, "deactivate", None)
            if callable(deactivate):
                try:
                    deactivate(DeactivateReason.SHUTDOWN)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as exc:  # noqa: BLE001
                    self.breaker.record_failure(plugin_id, "deactivate", exc)
                    self._sink.emit_exception(
                        plugin_id, Codes.DEACTIVATE_FAILED, exc, scope="deactivate"
                    )
            self._call_hook(record, "on_shutdown", plugin_id, SHUTDOWN_DEADLINE_MS)
            record.state = PluginState.DEACTIVATED

    def deactivate(self, plugin_id: str, reason: DeactivateReason = DeactivateReason.USER_DISABLED) -> None:
        """Runtime deactivation of one plugin (no module unload; section 5)."""
        for record in self._records:
            if record.candidate.plugin_id != plugin_id and not (
                record.manifest is not None and record.manifest.id == plugin_id
            ):
                continue
            if record.state != PluginState.ACTIVATED:
                continue
            deactivate = getattr(record.entry_object, "deactivate", None)
            if callable(deactivate):
                try:
                    deactivate(reason)
                except (KeyboardInterrupt, SystemExit):
                    raise
                except BaseException as exc:  # noqa: BLE001
                    self.breaker.record_failure(plugin_id, "deactivate", exc)
                    self._sink.emit_exception(
                        plugin_id, Codes.DEACTIVATE_FAILED, exc, scope="deactivate"
                    )
            record.state = PluginState.DEACTIVATED

    # -- reporting -------------------------------------------------------

    def records(self) -> tuple[PluginRecord, ...]:
        return tuple(record_to_public(record) for record in self._records)

    def _report(self) -> LoadReport:
        return LoadReport(
            plugins=self.records(),
            diagnostics=self._sink.diagnostics(),
        )


def _plugin_id_of(record: _Discovered) -> str:
    if record.plugin_id:
        return record.plugin_id
    if record.manifest is not None:
        return record.manifest.id
    return record.candidate.plugin_id


def record_to_public(record: _Discovered) -> PluginRecord:
    """Expose the loader's private record as the frozen public one."""
    manifest = record.manifest or record.candidate.manifest
    return PluginRecord(
        plugin_id=_plugin_id_of(record),
        state=record.state,
        source=record.candidate.source,
        path=str(record.candidate.path) if record.candidate.path is not None else None,
        manifest=manifest,
        version=manifest.version if manifest is not None else "",
        reason=record.reason,
        detail=record.detail,
        order=record.candidate.order,
        entry_module=record.module,
        entry_object=record.entry_object,
        registry=record.registry,
        diagnostics=tuple(record.diagnostics),
    )


__all__ = [
    "BUILTIN_GROUP",
    "FORBIDDEN_IMPORTS",
    "FORBIDDEN_IMPORT_TIME_CALLS",
    "LoadReport",
    "MANIFEST_NAME",
    "PATH_ENV_VAR",
    "PACKAGE_PREFIX",
    "PluginCandidate",
    "PluginLoader",
    "PluginRecord",
    "PluginSource",
    "SourceViolation",
    "default_plugin_root",
    "plugin_roots_from_env",
    "record_to_public",
    "scan_module_source",
    "scan_plugin_sources",
]
