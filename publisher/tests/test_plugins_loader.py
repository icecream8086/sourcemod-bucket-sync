"""Contract tests for discovery, import and the lifecycle (sections 4 and 5).

The interesting assertions are about *ordering*: the loader must reject a plugin
before importing it, must never touch ``sys.path``, and must isolate one broken
plugin from the rest of the host. ``start()`` is split from ``load()`` so the
``loaded -> registered -> activated`` hand-off is observable.
"""

from __future__ import annotations

import ast
import shutil
import sys
import types
from pathlib import Path

import pytest

from bucket_publisher import plugin_api
from bucket_publisher.plugins import loader as loader_module
from bucket_publisher.plugins.builtin.BUILTIN_PLUGINS import BUILTIN_PLUGINS, BuiltinPluginSpec
from bucket_publisher.plugins.diagnostics import Codes, DiagnosticSink
from bucket_publisher.plugins.hash_plugin import write_manifest
from bucket_publisher.plugins.loader import (
    PACKAGE_PREFIX,
    PluginLoader,
    default_plugin_root,
    plugin_roots_from_env,
    scan_module_source,
    scan_plugin_sources,
)
from bucket_publisher.plugins.registry import ExtensionRegistry, HostPluginContext
from bucket_publisher.plugins.state_store import STATE_FILE_NAME, StateStore

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
FIXTURES = REPO / "tests" / "fixtures" / "plugins"


def imported_ids() -> list[str]:
    return list(getattr(sys, "__bsp_test_imports__", []))


def reset_imports() -> None:
    if hasattr(sys, "__bsp_test_imports__"):
        delattr(sys, "__bsp_test_imports__")


@pytest.fixture(autouse=True)
def _isolated_modules():
    reset_imports()
    before = {name for name in sys.modules if name.startswith(("bsp_plugin_", "bsp_test_"))}
    sys.modules.pop("bsp_test_builtin_module", None)
    yield
    reset_imports()
    for name in [
        n for n in sys.modules if n.startswith(("bsp_plugin_", "bsp_test_")) and n not in before
    ]:
        sys.modules.pop(name, None)


def make_loader(tmp_path: Path, plugin_root: Path | None = None, **kwargs) -> PluginLoader:
    root = plugin_root if plugin_root is not None else tmp_path / "empty-plugins"
    root.mkdir(parents=True, exist_ok=True)
    kwargs.setdefault("use_env_roots", False)
    return PluginLoader(
        data_dir=tmp_path / "data",
        plugin_root=root,
        state_store=StateStore.for_data_dir(tmp_path / "data"),
        **kwargs,
    )


def install(tmp_path: Path, name: str, root_name: str = "plugins") -> Path:
    root = tmp_path / root_name
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    shutil.copytree(FIXTURES / name, target)
    return target


def build_plugin(
    root: Path,
    plugin_id: str,
    source: str,
    *,
    capabilities: tuple[str, ...] = (),
    api_version: int = 1,
    entry: str = "plugin:plugin",
) -> Path:
    """Build a throwaway on-disk plugin (manifest + sources + sidecar)."""
    directory = root / plugin_id
    directory.mkdir(parents=True, exist_ok=True)
    caps = ", ".join(f'"{cap}"' for cap in capabilities)
    (directory / "plugin.toml").write_text(
        "\n".join(
            [
                "[plugin]",
                f'id = "{plugin_id}"',
                'name = "Generated Fixture"',
                'version = "1.0.0"',
                f"api_version = {api_version}",
                'min_app_version = "0.1.0"',
                f'entry = "{entry}"',
                f"capabilities = [{caps}]",
                "permissions = []",
                "",
            ]
        ),
        encoding="utf-8",
        newline="\n",
    )
    (directory / "plugin.py").write_text(source, encoding="utf-8", newline="\n")
    write_manifest(directory)
    return directory


# ---------------------------------------------------------------------------
# Discovery order
# ---------------------------------------------------------------------------


def test_discovery_order_is_builtin_then_roots_then_entry_points(tmp_path: Path) -> None:
    spec, _module = _builtin_plugin("com.example.builtin")
    root_a = tmp_path / "root-a"
    root_a.mkdir()
    install(tmp_path, "bad_api_version", root_name="root-a")
    fake_point = _FakeEntryPoint("com.example.dev", _DevPlugin())

    loader = make_loader(
        tmp_path,
        tmp_path / "empty",
        builtin_specs=[spec],
        extra_roots=[root_a],
        entry_points=lambda: [fake_point],
        discover_entry_points=True,
    )
    candidates = loader.discover()

    assert [candidate.plugin_id for candidate in candidates] == [
        "com.example.builtin",
        "com.example.badapi",
        "com.example.dev",
    ]
    assert [candidate.source for candidate in candidates] == ["builtin", "disk", "entry-point"]


def test_bsp_plugin_path_roots_are_ordered_first_wins(tmp_path: Path, monkeypatch) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    install(tmp_path, "ok_plugin", root_name="first")
    install(tmp_path, "bad_api_version", root_name="second")
    monkeypatch.setenv(
        loader_module.PATH_ENV_VAR, f"{first}{';' if loader_module.os.name == 'nt' else ':'}{second}"
    )

    loader = PluginLoader(
        data_dir=tmp_path / "data",
        plugin_root=tmp_path / "empty",
        builtin_specs=[],
        entry_points=lambda: [],
    )
    assert plugin_roots_from_env() == (first, second)
    candidates = loader.discover()

    assert [candidate.plugin_id for candidate in candidates] == [
        "com.example.ok",
        "com.example.badapi",
    ]


def test_missing_discovery_root_is_info_not_error(tmp_path: Path) -> None:
    loader = PluginLoader(
        data_dir=tmp_path / "data",
        plugin_root=tmp_path / "absent-root",  # deliberately never created
        state_store=StateStore.for_data_dir(tmp_path / "data"),
        use_env_roots=False,
        entry_points=lambda: [],
    )
    report = loader.load()

    assert Codes.DISCOVERY_ROOT_MISSING in report.codes()
    assert report.plugins == ()
    # never an error severity for a missing directory (section 15.2 item 3)
    assert all(
        diagnostic.severity == "info"
        for diagnostic in report.diagnostics
        if diagnostic.code == Codes.DISCOVERY_ROOT_MISSING
    )


def test_builtin_wins_over_disk_duplicate(tmp_path: Path) -> None:
    spec, module = _builtin_plugin("com.example.ok")
    plugin = install(tmp_path, "ok_plugin")

    loader = make_loader(tmp_path, plugin.parent, builtin_specs=[spec], entry_points=lambda: [])
    report = loader.start()

    assert imported_ids() == []  # the disk copy never imported
    builtin = report.get("com.example.ok")
    assert builtin is not None
    assert builtin.state == "activated"
    assert builtin.source == "builtin"
    duplicate = [r for r in report.plugins if r.state == "quarantined"]
    assert len(duplicate) == 1
    assert Codes.MANIFEST_DUPLICATE_ID in [d.code for d in duplicate[0].diagnostics]
    message = duplicate[0].diagnostics[0].message
    assert str(plugin) in message
    # section 4: the diagnostic names both sources *and* both versions
    assert "first_version=1.0.0" in message
    assert "second_version=1.0.0" in message
    assert module.plugin.activated is True


# ---------------------------------------------------------------------------
# The gates: state -> manifest -> integrity before any import
# ---------------------------------------------------------------------------


def test_disabled_state_skips_without_importing(tmp_path: Path) -> None:
    plugin = install(tmp_path, "ok_plugin")
    StateStore.for_data_dir(tmp_path / "data").set_enabled(
        "com.example.ok", False, reason="user_disabled"
    )

    loader = make_loader(tmp_path, plugin.parent)
    report = loader.start()

    record = report.get("com.example.ok")
    assert record is not None
    assert record.state == "quarantined"
    assert record.reason == "user_disabled"
    assert record.detail == Codes.DISABLED_SKIPPED
    assert imported_ids() == []
    assert PACKAGE_PREFIX + "com.example.ok" not in sys.modules


def test_manifest_failure_never_imports(tmp_path: Path) -> None:
    plugin = install(tmp_path, "bad_api_version")

    loader = make_loader(tmp_path, plugin.parent)
    report = loader.load()

    record = report.get("com.example.badapi")
    assert record is not None
    assert record.state == "quarantined"
    assert record.reason == "manifest"
    assert record.detail == Codes.MANIFEST_API_TOO_NEW
    assert imported_ids() == []


def test_manifest_is_checked_before_integrity(tmp_path: Path) -> None:
    plugin = install(tmp_path, "bad_api_version")
    (plugin / "plugin.sha256").unlink()  # both are broken; manifest must win

    loader = make_loader(tmp_path, plugin.parent)
    report = loader.load()

    record = report.get("com.example.badapi")
    assert record is not None
    assert record.reason == "manifest"
    assert record.detail == Codes.MANIFEST_API_TOO_NEW


def test_ast_rejects_sqlite3_before_import(tmp_path: Path) -> None:
    plugin = install(tmp_path, "sqlite_plugin")

    loader = make_loader(tmp_path, plugin.parent)
    report = loader.load()

    record = report.get("com.example.sqlite")
    assert record is not None
    assert record.state == "quarantined"
    assert record.detail == Codes.CONTRACT_MISMATCH
    assert imported_ids() == []


def test_ast_rejects_import_time_widget(tmp_path: Path) -> None:
    plugin = install(tmp_path, "import_time_widget")

    loader = make_loader(tmp_path, plugin.parent)
    report = loader.load()

    record = report.get("com.example.widget")
    assert record is not None
    assert record.state == "quarantined"
    assert record.detail == Codes.IMPORT_SIDE_EFFECT
    assert imported_ids() == []
    # PySide6 is never imported by the host: the gate runs on the AST only.
    assert Codes.IMPORT_SIDE_EFFECT in report.codes()


def test_ast_rejects_os_environ_credential_bypass(tmp_path: Path) -> None:
    root = tmp_path / "plugins"
    build_plugin(
        root,
        "com.example.envy",
        "import os\n\nSECRET = os.environ['BUCKET_SECRET_KEY']\n",
    )

    loader = make_loader(tmp_path, root)
    report = loader.load()

    record = report.get("com.example.envy")
    assert record is not None
    assert record.state == "quarantined"
    assert record.detail == Codes.CREDENTIAL_BYPASS


def test_scan_module_source_reports_violation_kinds(tmp_path: Path) -> None:
    cases = {
        "sqlite": ("import sqlite3\n", Codes.CONTRACT_MISMATCH),
        "app_layer": (
            "from bucket_publisher.application import publish_service\n",
            Codes.CONTRACT_MISMATCH,
        ),
        "widget": (
            "from PySide6.QtWidgets import QWidget\nW = QWidget()\n",
            Codes.IMPORT_SIDE_EFFECT,
        ),
        "thread": ("import threading\nt = threading.Thread(target=print)\n", Codes.IMPORT_SIDE_EFFECT),
        "clean": ("def build():\n    return object()\n", None),
    }
    for name, (source, expected) in cases.items():
        file = tmp_path / f"{name}.py"
        file.write_text(source, encoding="utf-8")
        violations = scan_module_source(file)
        if expected is None:
            assert violations == (), name
        else:
            assert expected in [violation.code for violation in violations], name


# ---------------------------------------------------------------------------
# Import mechanics: package object first, relative imports, no sys.path change
# ---------------------------------------------------------------------------


def test_multi_file_plugin_uses_relative_imports(tmp_path: Path) -> None:
    plugin = install(tmp_path, "multi_file_plugin")
    loader = make_loader(tmp_path, plugin.parent)
    sys_path_before = list(sys.path)

    report = loader.start()

    package = PACKAGE_PREFIX + "com.example.multi"
    assert sys.path == sys_path_before
    assert package in sys.modules
    assert sys.modules[package].__path__ == [str(plugin)]
    assert package + ".helpers" in sys.modules
    assert package + ".entry" in sys.modules
    record = report.get("com.example.multi")
    assert record is not None
    assert record.state == "activated"
    assert record.registry is not None
    assert record.registry.counts() == {"validator": 1}
    assert imported_ids() == ["com.example.multi"]


def test_absolute_sibling_import_is_rejected(tmp_path: Path) -> None:
    plugin = install(tmp_path, "absolute_import_plugin")
    loader = make_loader(tmp_path, plugin.parent)
    sys_path_before = list(sys.path)

    report = loader.load()

    record = report.get("com.example.absolute")
    assert record is not None
    assert sys.path == sys_path_before
    assert record.state == "quarantined"
    assert record.detail == Codes.IMPORT_FAILED
    assert Codes.IMPORT_FAILED in report.codes()
    assert "helpers" not in sys.modules


def test_sys_path_is_never_modified_by_a_failing_load(tmp_path: Path) -> None:
    plugin = install(tmp_path, "raising_activate")
    loader = make_loader(tmp_path, plugin.parent)
    before = list(sys.path)

    loader.start()

    assert sys.path == before


def test_duplicate_id_lower_priority_root_is_quarantined(tmp_path: Path) -> None:
    # ``extra_roots`` model ``$BSP_PLUGIN_PATH``, so they outrank
    # ``<exe_dir>/plugins`` (the loader's own root): the copy in the extra root
    # wins and the one in the loader root is quarantined.
    first = install(tmp_path, "ok_plugin", root_name="first")
    second = tmp_path / "second"
    second.mkdir()
    shutil.copytree(FIXTURES / "duplicate_ok_plugin", second / "ok_plugin")

    loader = make_loader(tmp_path, second, extra_roots=[first.parent])
    report = loader.start()

    winner = report.get("com.example.ok")
    assert winner is not None
    assert winner.state == "activated"
    assert winner.path == str(first)
    duplicates = [
        record
        for record in report.plugins
        if record.state == "quarantined" and record.source == "disk"
    ]
    assert len(duplicates) == 1
    assert Codes.MANIFEST_DUPLICATE_ID in [d.code for d in duplicates[0].diagnostics]
    text = duplicates[0].diagnostics[0].message
    assert str(first) in text
    assert str(second / "ok_plugin") in text


# ---------------------------------------------------------------------------
# Registry contract
# ---------------------------------------------------------------------------


def test_ok_plugin_registers_every_declared_point(tmp_path: Path) -> None:
    plugin = install(tmp_path, "ok_plugin")
    loader = make_loader(tmp_path, plugin.parent)

    report = loader.start()

    record = report.get("com.example.ok")
    assert record is not None
    assert record.state == "activated"
    assert record.registry is not None
    assert record.registry.counts() == {
        "validator": 1,
        "ui_action": 1,
        "settings_section": 1,
        "lifecycle": 1,
    }
    assert record.registry.missing_declared() == ()
    # 4.20: ordering is (-priority, extension_id) and only the lifecycle point
    # has no id attribute, so its derived id falls back to the positional form.
    assert record.registry.entries(plugin_api.ExtensionPoint.VALIDATOR)[0].extension_id == (
        "ok-validator"
    )
    lifecycle = record.entry_object.lifecycle
    assert "loaded" in lifecycle.calls


def test_undeclared_registration_raises_contract_mismatch(tmp_path: Path) -> None:
    plugin = install(tmp_path, "undeclared_register")

    loader = make_loader(tmp_path, plugin.parent)
    report = loader.start()

    record = report.get("com.example.undeclared")
    assert record is not None
    assert record.state == "quarantined"
    assert record.detail == Codes.CONTRACT_MISMATCH
    assert any(
        "registered_not_declared" in diagnostic.message for diagnostic in record.diagnostics
    )


def test_declared_but_unregistered_is_quarantined(tmp_path: Path) -> None:
    plugin = install(tmp_path, "declared_not_registered")

    loader = make_loader(tmp_path, plugin.parent)
    report = loader.start()

    record = report.get("com.example.declared")
    assert record is not None
    assert record.state == "quarantined"
    assert record.detail == Codes.CONTRACT_MISMATCH
    assert any(
        "declared_not_registered" in diagnostic.message for diagnostic in record.diagnostics
    )


def test_registry_closes_after_activate(tmp_path: Path) -> None:
    manifest = plugin_api.PluginManifest(
        id="com.example.registry",
        name="Registry Test",
        version="1.0.0",
        api_version=1,
        min_app_version="0.1.0",
        entry_module="plugin",
        entry_attr="plugin",
        capabilities=("validator",),
    )
    registry = ExtensionRegistry(manifest)
    context = HostPluginContext(
        manifest=manifest,
        registry=registry,
        sink=DiagnosticSink(),
        app_version="0.1.0",
        api_version=1,
        paths=plugin_api.PluginPaths(data_dir="x", cache_dir="y"),
    )
    context.register_validator(object())
    with pytest.raises(plugin_api.ContractMismatch):
        context.register_exporter(object())  # open registry: declaration wins
    registry.close()

    with pytest.raises(plugin_api.RegistrationClosedError):
        context.register_validator(object())


def test_activated_plugin_cannot_register_later(tmp_path: Path) -> None:
    plugin = install(tmp_path, "ok_plugin")
    loader = make_loader(tmp_path, plugin.parent)
    report = loader.start()
    record = report.get("com.example.ok")
    assert record is not None
    assert record.registry is not None and record.registry.is_closed

    with pytest.raises(plugin_api.RegistrationClosedError):
        record.registry.register(plugin_api.ExtensionPoint.VALIDATOR, object())


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


def test_lifecycle_states_and_single_deactivate(tmp_path: Path) -> None:
    plugin = install(tmp_path, "ok_plugin")
    loader = make_loader(tmp_path, plugin.parent)

    registered = loader.start(activate=False)
    record = registered.get("com.example.ok")
    assert record is not None
    assert record.state == "registered"
    assert record.entry_object is not None
    assert record.registry is not None and record.registry.is_closed is True

    activated = loader.activate_all()
    record = activated.get("com.example.ok")
    assert record is not None
    assert record.state == "activated"
    lifecycle = record.entry_object.lifecycle
    assert lifecycle.calls[0] == "loaded"
    assert lifecycle.calls[1][0] == "app_ready"

    loader.shutdown()
    loader.shutdown()  # idempotent: deactivate must run exactly once
    record = loader.records()[0]
    assert record.state == "deactivated"
    assert record.entry_object.deactivated == [plugin_api.DeactivateReason.SHUTDOWN]
    assert ("shutdown", loader_module.SHUTDOWN_DEADLINE_MS) in lifecycle.calls


def test_raising_activate_is_quarantined(tmp_path: Path) -> None:
    plugin = install(tmp_path, "raising_activate")

    loader = make_loader(tmp_path, plugin.parent)
    report = loader.start()

    record = report.get("com.example.raising")
    assert record is not None
    assert record.state == "quarantined"
    assert record.detail == Codes.ACTIVATE_FAILED
    assert Codes.ACTIVATE_FAILED in report.codes()
    assert imported_ids() == ["com.example.raising"]  # import succeeded, activation did not


# ---------------------------------------------------------------------------
# Breaker
# ---------------------------------------------------------------------------


def _boom() -> None:
    raise RuntimeError("handler exploded")


def test_five_exceptions_trip_the_breaker_and_write_crash_state(tmp_path: Path) -> None:
    plugin = install(tmp_path, "ok_plugin")
    loader = make_loader(tmp_path, plugin.parent)
    loader.start()

    results = [
        loader.invoke("com.example.ok", "probe", "probe", _boom) for _ in range(5)
    ]

    assert results == [None] * 5
    assert loader.breaker.tripped("com.example.ok")
    state = loader.state_store.load().get("com.example.ok")
    assert state is not None
    assert state.enabled is False
    assert state.reason == "crash"
    assert state.failure_count >= 5
    assert state.last_error == Codes.HANDLER_RAISED
    record = loader.records()[0]
    assert record.state == "quarantined"
    assert record.reason == "crash"
    assert Codes.BREAKER_TRIPPED in loader.diagnostic_sink.codes()

    loader.enable("com.example.ok")
    assert loader.breaker.tripped("com.example.ok") is False
    state = loader.state_store.load().get("com.example.ok")
    assert state is not None
    assert state.enabled is True
    assert state.failure_count == 0
    # section 7.2: a manual re-enable reactivates without a restart.
    recovered = loader.records()[0]
    assert recovered.state == "activated"
    assert recovered.registry is not None
    assert recovered.registry.counts()["validator"] == 1


def test_same_thread_reentry_is_dropped(tmp_path: Path) -> None:
    loader = make_loader(tmp_path)
    calls: list[str] = []

    def outer() -> str:
        calls.append("outer")
        nested = loader.invoke("com.example.ok", "EntryChanged", "event", lambda: calls.append("inner"))
        assert nested is None  # same thread + same kind already in flight -> dropped
        return "outer"

    assert loader.invoke("com.example.ok", "EntryChanged", "event", outer) == "outer"
    assert calls == ["outer"]
    assert Codes.EVENT_REENTRY in loader.diagnostic_sink.codes()
    assert loader.breaker.state("com.example.ok").reentry_count == 1


def test_concurrent_same_kind_from_another_thread_is_not_serialised(tmp_path: Path) -> None:
    """R2-02: the host never serialises by plugin id; only same-thread reentry."""
    import threading

    loader = make_loader(tmp_path)
    entered = threading.Event()
    release = threading.Event()
    results: list[str] = []

    def slow() -> str:
        entered.set()
        assert release.wait(timeout=5), "the other thread never ran: host serialised"
        return "slow"

    worker = threading.Thread(
        target=lambda: results.append(loader.invoke("com.example.ok", "probe", "probe", slow))
    )
    worker.start()
    assert entered.wait(timeout=5)

    # Different thread, same plugin, same kind: contract says this must run.
    assert loader.invoke("com.example.ok", "probe", "probe", lambda: "fast") == "fast"
    release.set()
    worker.join(timeout=5)
    assert results == ["slow"]
    assert Codes.EVENT_REENTRY not in loader.diagnostic_sink.codes()


def test_three_over_budget_calls_trip_the_breaker(tmp_path: Path) -> None:
    plugin = install(tmp_path, "ok_plugin")
    loader = make_loader(tmp_path, plugin.parent, clock=_StepClock(0.3))
    loader.start(activate=False)

    for _ in range(3):
        loader.invoke("com.example.ok", "render", "exporter.render", lambda: 1)

    assert loader.breaker.tripped("com.example.ok")
    assert Codes.HANDLER_BUDGET in loader.diagnostic_sink.codes()
    assert loader.state_store.load().get("com.example.ok").reason == "crash"


def test_keyboard_interrupt_is_not_swallowed(tmp_path: Path) -> None:
    loader = make_loader(tmp_path)

    def interrupt() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        loader.invoke("com.example.ok", "event", "event", interrupt)


# ---------------------------------------------------------------------------
# Entry points (development only) and path separation
# ---------------------------------------------------------------------------


def test_entry_point_plugin_loads_without_manifest(tmp_path: Path) -> None:
    loader = make_loader(
        tmp_path,
        entry_points=lambda: [_FakeEntryPoint("com.example.dev", _DevPlugin())],
        discover_entry_points=True,
    )

    report = loader.start()

    record = report.get("com.example.dev")
    assert record is not None
    assert record.source == "entry-point"
    assert record.state == "activated"
    assert record.manifest is None
    assert Codes.ENTRY_POINT_DEV in [d.code for d in record.diagnostics or (report.diagnostics)]


def test_plugin_root_ignores_meipass(tmp_path: Path, monkeypatch) -> None:
    exe_dir = tmp_path / "app"
    meipass = tmp_path / "meipass"
    exe_dir.mkdir()
    meipass.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "BucketPublisher.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(meipass), raising=False)

    root = default_plugin_root()

    assert root == exe_dir / "plugins"
    assert "meipass" not in str(root).lower()


def test_loader_never_creates_a_workspace_database(tmp_path: Path) -> None:
    plugin = install(tmp_path, "ok_plugin")
    loader = make_loader(tmp_path, plugin.parent)

    loader.start()
    loader.shutdown()

    assert not (tmp_path / "data" / "workspace.sqlite").exists()
    written = sorted(
        path.relative_to(tmp_path / "data").as_posix()
        for path in (tmp_path / "data").rglob("*")
        if path.is_file()
    )
    # The host writes state.toml only, and only when a state change happened;
    # a clean run writes nothing at all. Never a database.
    assert written in ([], ["plugins/state.toml"])


# ---------------------------------------------------------------------------
# The host itself must stay Qt-free / DB-free / layer-clean
# ---------------------------------------------------------------------------


def test_plugin_host_modules_import_neither_qt_nor_sqlite_nor_upward_layers() -> None:
    sources = [
        SRC / "bucket_publisher" / "plugin_api.py",
        SRC / "bucket_publisher" / "ports" / "plugin_extensions.py",
        *sorted((SRC / "bucket_publisher" / "plugins").rglob("*.py")),
    ]
    allowed_infrastructure = "bucket_publisher.infrastructure.packaging"
    offenders: list[str] = []
    for path in sources:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    prefix = "bucket_publisher." if node.level == 2 else ""
                    names = [prefix + (node.module or "")]
                else:
                    names = [node.module or ""]
            else:
                continue
            for name in names:
                forbidden = (
                    name == "sqlite3"
                    or name.startswith(("PySide6", "boto3", "bucket_publisher.application",
                                        "bucket_publisher.ui"))
                    or name == "bucket_publisher"
                )
                if name.startswith("bucket_publisher.infrastructure") and not name.startswith(
                    allowed_infrastructure
                ):
                    forbidden = True
                if forbidden:
                    offenders.append(f"{path.relative_to(REPO)}:{node.lineno} -> {name}")
    assert not offenders, offenders


def test_builtin_registry_is_a_static_tuple_of_valid_specs() -> None:
    assert isinstance(BUILTIN_PLUGINS, tuple)
    for spec in BUILTIN_PLUGINS:
        assert isinstance(spec, BuiltinPluginSpec)
        assert plugin_api.ExtensionPoint.STORAGE_BACKEND is not None
        assert spec.manifest.id
    # M3 ships the host only; the reference plugins arrive with their milestone.
    assert BUILTIN_PLUGINS == ()


def test_scan_plugin_sources_is_deterministic(tmp_path: Path) -> None:
    plugin = install(tmp_path, "ok_plugin")
    first = scan_plugin_sources(plugin)
    second = scan_plugin_sources(plugin)
    assert first == second
    assert first == ()


# ---------------------------------------------------------------------------
# The context facades of section 6 (what a plugin can actually reach)
# ---------------------------------------------------------------------------


def _make_context(**kwargs):
    from bucket_publisher.plugins.registry import HostPluginContext

    manifest = plugin_api.PluginManifest(
        id="com.example.ctx",
        name="Context Test",
        version="1.0.0",
        api_version=1,
        min_app_version="0.1.0",
        entry_module="plugin",
        entry_attr="plugin",
        capabilities=("validator",),
    )
    registry = ExtensionRegistry(manifest)
    return HostPluginContext(
        manifest=manifest,
        registry=registry,
        sink=DiagnosticSink(),
        app_version="0.1.0",
        api_version=1,
        paths=plugin_api.PluginPaths(data_dir="data", cache_dir="cache", plugin_dir="plugins"),
        **kwargs,
    )


def test_translator_prefixes_keys_and_never_shows_the_key_name() -> None:
    context = _make_context()

    assert context.i18n.tr("page.title", "Workshop") == "Workshop"
    assert context.i18n.tr("page.title") == "\u2014"  # no default: em dash, not the key
    assert context.i18n.tr("page.title", "{n} entries", n=3) == "3 entries"
    assert context.i18n.prefix("page.title") == "plugin.com.example.ctx.page.title"


def test_settings_reject_secret_fields_and_undeclared_names() -> None:
    from bucket_publisher.plugins.registry import HostPluginSettings

    settings = HostPluginSettings("com.example.ctx")
    with pytest.raises(ValueError):
        settings.declare(plugin_api.SettingField(name="api_secret", type="str"))
    settings.declare(plugin_api.SettingField(name="label", type="str", default="x"))
    with pytest.raises(KeyError):
        settings.get("unknown")
    with pytest.raises(KeyError):
        settings.set("unknown", 1)
    with pytest.raises(ValueError):
        settings.set("label", 5)  # declared str
    settings.set("label", "y")
    assert settings.get("label") == "y"


def test_events_only_publish_inside_the_plugin_namespace() -> None:
    from bucket_publisher.plugins.diagnostics import PluginDiagnostic

    context = _make_context()

    with pytest.raises(ValueError):
        context.events.publish(EntryChangedPlaceholder())  # host event: read-only
    context.events.publish(PluginDiagnostic(code="plugin.error.x"))  # diagnostics allowed
    # A plugin's own event class lives in its own synthetic package, which is
    # how "own plugin.<id>.* kinds" is expressed for class-based events.
    own = type("CustomEvent", (), {"__module__": "bsp_plugin_com.example.ctx.custom"})()
    context.events.publish(own)
    context.events.publish("plugin.com.example.ctx.custom.ping")
    with pytest.raises(ValueError):
        context.events.publish("EntryChanged")
    subscription = context.events.subscribe("EntryChanged", lambda _event: None)
    subscription.cancel()
    assert context.redact("Authorization: Bearer xyz") == "Authorization: ***"


class EntryChangedPlaceholder:
    """Stands in for a host event a plugin may not republish."""


def test_registry_sorts_by_priority_then_extension_id() -> None:
    low = plugin_api.PluginManifest(
        id="com.example.low",
        name="Low",
        version="1.0.0",
        api_version=1,
        min_app_version="0.1.0",
        entry_module="plugin",
        entry_attr="plugin",
        capabilities=("validator",),
        priority=0,
    )
    high = replace_manifest_priority(low, 100, "com.example.high")

    class Val:
        def __init__(self, validator_id: str) -> None:
            self.validator_id = validator_id

        def validate(self, entry, ctx):  # pragma: no cover - not called here
            return ()

    low_registry = ExtensionRegistry(low)
    low_registry.register(plugin_api.ExtensionPoint.VALIDATOR, Val("b-validator"))
    high_registry = ExtensionRegistry(high)
    high_registry.register(plugin_api.ExtensionPoint.VALIDATOR, Val("a-validator"))

    combined = sorted(
        (*low_registry.entries(), *high_registry.entries()),
        key=lambda entry: entry.sort_key,
    )
    assert [entry.extension_id for entry in combined] == ["a-validator", "b-validator"]
    assert combined[0].priority == 100


def replace_manifest_priority(manifest, priority: int, plugin_id: str):
    return plugin_api.PluginManifest(
        id=plugin_id,
        name=manifest.name,
        version=manifest.version,
        api_version=manifest.api_version,
        min_app_version=manifest.min_app_version,
        entry_module=manifest.entry_module,
        entry_attr=manifest.entry_attr,
        capabilities=manifest.capabilities,
        priority=priority,
    )


# ---------------------------------------------------------------------------
# Diagnostics: dedupe window, redaction, no traceback echo
# ---------------------------------------------------------------------------


def test_diagnostics_merge_repeated_code_within_the_window() -> None:
    clock = _StepClock(0.1)
    sink = DiagnosticSink(clock=clock)

    first = sink.emit("com.example.ok", "error", Codes.HANDLER_RAISED, scope="probe")
    second = sink.emit("com.example.ok", "error", Codes.HANDLER_RAISED, scope="probe")

    assert first.counted == 1
    assert second.counted == 2
    assert len(sink.diagnostics()) == 1
    assert sink.count(Codes.HANDLER_RAISED) == 2


def test_diagnostics_do_not_store_a_traceback_by_default() -> None:
    sink = DiagnosticSink(dev_mode=False)
    try:
        raise RuntimeError("boom")
    except RuntimeError as exc:
        diagnostic = sink.emit_exception("com.example.ok", Codes.HANDLER_RAISED, exc)

    assert diagnostic.traceback is None
    assert diagnostic.detail is not None and "boom" in diagnostic.detail
    assert sink.diagnostics()[0].traceback is None


def test_diagnostics_redact_details() -> None:
    sink = DiagnosticSink()
    plugin_api.register_secret("very-secret-value")
    try:
        diagnostic = sink.emit(
            "com.example.ok",
            "error",
            Codes.HANDLER_RAISED,
            detail="failed for key very-secret-value",
        )
    finally:
        plugin_api.clear_known_secrets()

    assert "very-secret-value" not in (diagnostic.detail or "")
    assert "***" in (diagnostic.detail or "")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _StepClock:
    """Deterministic clock: every read advances by ``step`` seconds."""

    def __init__(self, step: float) -> None:
        self._value = 0.0
        self._step = step

    def __call__(self) -> float:
        self._value += self._step
        return self._value


class _DevPlugin:
    def __init__(self) -> None:
        self.activated = False
        self.deactivated = []

    def activate(self, ctx) -> None:
        self.activated = True

    def deactivate(self, reason) -> None:
        self.deactivated.append(reason)


class _FakeEntryPoint:
    def __init__(self, name: str, target) -> None:
        self.name = name
        self.value = f"tests:{name}"
        self._target = target

    def load(self):
        return self._target


def _builtin_plugin(plugin_id: str) -> tuple[BuiltinPluginSpec, types.ModuleType]:
    manifest = plugin_api.PluginManifest(
        id=plugin_id,
        name="Builtin Fixture",
        version="1.0.0",
        api_version=1,
        min_app_version="0.1.0",
        entry_module="builtin_entry",
        entry_attr="plugin",
        capabilities=(),
    )
    module = types.ModuleType("bsp_test_builtin_module")

    class Plugin:
        manifest = None

        def __init__(self) -> None:
            self.activated = False
            self.deactivated = []

        def activate(self, ctx) -> None:
            self.activated = True

        def deactivate(self, reason) -> None:
            self.deactivated.append(reason)

    module.plugin = Plugin()
    sys.modules["bsp_test_builtin_module"] = module
    return BuiltinPluginSpec(manifest=manifest, module="bsp_test_builtin_module"), module
