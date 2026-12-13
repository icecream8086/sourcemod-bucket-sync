"""``EntriesController``: real services + real ``TaskRunner`` + fake storage.

Every test drives the controller exactly like the view does (method call) and
waits on a Qt signal with a timeout -- no ``sleep``, no event-loop polling.  The
service stack is the real application layer over ``tests/fakes.py``, so a
successful call is proven by the catalog row, not by a mocked return value.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QCoreApplication, QThread

from bucket_publisher.application.catalog_service import CatalogService
from bucket_publisher.application.entry_service import EntryService
from bucket_publisher.application.export_service import ExportService
from bucket_publisher.application.import_service import ImportService
from bucket_publisher.application.sync_map_codec import render_sync_map
from bucket_publisher.domain.models import EntryOrigin, EntryStatus, MapEntry
from bucket_publisher.ui.controllers.entries_controller import (
    EntriesController,
    EntryFilter,
    UNSET_FIELD,
)
from bucket_publisher.ui.tasks import TaskRunner
from fakes import (
    FakeClock,
    FakeConfigStore,
    FakeEventBus,
    FakeSyncMapGateway,
    InMemoryCatalog,
)

SRC = Path(__file__).resolve().parents[1] / "src"
UI_ROOT = SRC / "bucket_publisher" / "ui"


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def stack() -> SimpleNamespace:
    catalog = InMemoryCatalog()
    clock = FakeClock()
    bus = FakeEventBus()
    config = FakeConfigStore()
    gateway = FakeSyncMapGateway()
    return SimpleNamespace(
        catalog=catalog,
        clock=clock,
        bus=bus,
        config=config,
        gateway=gateway,
        entries=EntryService(catalog, bus, clock),
        profiles=CatalogService(catalog, config, bus, clock),
        importer=ImportService(catalog, bus, clock, gateway),
        exporter=ExportService(
            catalog,
            config,
            bus,
            clock,
            gateway,
            path_exists=lambda _path: True,
        ),
    )


@pytest.fixture
def runner(qtbot) -> TaskRunner:
    task_runner = TaskRunner()
    yield task_runner
    assert task_runner.wait_for_done(5000)
    qtbot.waitUntil(lambda: task_runner.pending == 0, timeout=3000)


@pytest.fixture
def controller(stack: SimpleNamespace, runner: TaskRunner) -> EntriesController:
    ctrl = EntriesController(
        stack.entries,
        stack.profiles,
        stack.importer,
        stack.exporter,
        runner=runner,
    )
    yield ctrl
    ctrl.deleteLater()


def activate(stack: SimpleNamespace) -> int:
    profile = stack.catalog.add_profile()
    stack.profiles.set_active_profile(profile.id)
    return int(profile.id)


# --------------------------------------------------------------------------- #
# ledger
# --------------------------------------------------------------------------- #
def test_refresh_publishes_the_ledger(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    stack.catalog.add_entry(profile_id, "maps/a.bsp")
    stack.catalog.add_entry(profile_id, "maps/b.bsp")

    with qtbot.waitSignal(controller.entriesChanged, timeout=3000) as blocker:
        controller.refresh()

    rows = blocker.args[0]
    assert [row.key for row in rows] == ["maps/a.bsp", "maps/b.bsp"]


def test_refresh_without_profile_publishes_empty_list(qtbot, controller) -> None:
    with qtbot.waitSignal(controller.entriesChanged, timeout=3000) as blocker:
        controller.refresh()
    assert blocker.args[0] == []


def test_refresh_applies_the_status_filter(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    draft = stack.entries.create_entry(profile_id, "maps/draft.bsp")
    stack.entries.update_entry(
        draft.id, sync=False, expected_revision=draft.revision
    )
    stack.catalog.add_entry(profile_id, "maps/other.bsp")

    with qtbot.waitSignal(controller.entriesChanged, timeout=3000) as blocker:
        controller.refresh(EntryFilter(status=EntryStatus.DISABLED))

    rows = blocker.args[0]
    assert [row.key for row in rows] == ["maps/draft.bsp"]
    assert controller.filter.status is EntryStatus.DISABLED


def test_stale_refresh_result_is_ignored(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    stack.catalog.add_entry(profile_id, "maps/draft.bsp")
    uploaded = stack.catalog.add_entry(profile_id, "maps/up.bsp")
    stack.catalog.add_entry(
        profile_id,
        uploaded.key,
        status=EntryStatus.UPLOADED,
        sync=True,
    )
    seen: list[list[MapEntry]] = []
    controller.entriesChanged.connect(seen.append)

    controller.refresh(EntryFilter(status=EntryStatus.DRAFT))
    controller.refresh(EntryFilter(status=EntryStatus.UPLOADED))

    qtbot.waitUntil(
        lambda: bool(seen) and [row.key for row in seen[-1]] == ["maps/up.bsp"],
        timeout=3000,
    )


# --------------------------------------------------------------------------- #
# mutations
# --------------------------------------------------------------------------- #
def test_create_entry_writes_one_row(qtbot, stack, controller) -> None:
    profile_id = activate(stack)

    with qtbot.waitSignal(controller.entriesChanged, timeout=3000) as blocker:
        controller.create_entry("maps/new.bsp", None, True)

    rows = blocker.args[0]
    assert [row.key for row in rows] == ["maps/new.bsp"]
    assert len(stack.catalog.entry_rows(profile_id)) == 1
    stored = stack.catalog.entry_rows(profile_id)[0]
    assert stored.origin is EntryOrigin.MANUAL
    assert stored.status is EntryStatus.DRAFT


def test_create_entry_probes_the_local_file(qtbot, stack, controller, tmp_path) -> None:
    activate(stack)
    payload = b"sourcemod-bucket-sync"
    path = tmp_path / "addon.vpk"
    path.write_bytes(payload)

    with qtbot.waitSignal(controller.entriesChanged, timeout=3000):
        controller.create_entry("addons/addon.vpk", None, True, str(path))

    stored = stack.catalog.entry_rows(1)[0]
    assert stored.size == len(payload)
    assert stored.sha256 == hashlib.sha256(payload).hexdigest()
    assert stored.local_path == str(path)


def test_create_entry_validation_failure_emits_issues(qtbot, stack, controller) -> None:
    activate(stack)
    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker:
        controller.create_entry("", None, True)
    issues = blocker.args[0]
    assert [issue.code for issue in issues] == ["KEY_EMPTY"]
    assert stack.catalog.entry_rows(1) == []


def test_create_entry_without_profile_emits_issue(qtbot, controller) -> None:
    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker:
        controller.create_entry("maps/new.bsp")
    assert [issue.code for issue in blocker.args[0]] == ["PROFILE_REQUIRED"]


def test_update_entry_changes_the_key(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    entry = stack.catalog.add_entry(profile_id, "maps/old.bsp")

    with qtbot.waitSignal(controller.entriesChanged, timeout=3000) as blocker:
        controller.update_entry(entry.id, key="maps/renamed.bsp")

    assert [row.key for row in blocker.args[0]] == ["maps/renamed.bsp"]
    assert stack.catalog.entries[entry.id].key == "maps/renamed.bsp"


def test_update_entry_without_fields_is_a_no_op(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    entry = stack.catalog.add_entry(profile_id, "maps/keep.bsp")

    with qtbot.waitSignal(controller.entrySaved, timeout=3000):
        controller.update_entry(entry.id)
    assert stack.catalog.entries[entry.id].key == "maps/keep.bsp"
    assert UNSET_FIELD is not None


def test_set_sync_toggles_the_checkbox(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    entry = stack.catalog.add_entry(profile_id, "maps/a.bsp")

    with qtbot.waitSignal(controller.entrySaved, timeout=3000) as saved:
        controller.set_sync(entry.id, False)
    assert saved.args[0].sync is False

    with qtbot.waitSignal(controller.entriesChanged, timeout=3000) as blocker:
        controller.refresh()
    rows = blocker.args[0]
    assert rows[0].sync is False
    assert rows[0].status is EntryStatus.DISABLED


def test_delete_entries_removes_only_the_selection(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    first = stack.catalog.add_entry(profile_id, "maps/one.bsp")
    stack.catalog.add_entry(profile_id, "maps/two.bsp")

    with qtbot.waitSignal(controller.deleted, timeout=3000) as blocker:
        controller.delete_entries([first.id])

    assert blocker.args[0] == (first.id,)
    with qtbot.waitSignal(controller.entriesChanged, timeout=3000) as refreshed:
        controller.refresh()
    assert [row.key for row in refreshed.args[0]] == ["maps/two.bsp"]


def test_delete_entries_with_empty_list_does_nothing(qtbot, controller, runner) -> None:
    controller.delete_entries([])
    assert runner.pending == 0
    assert controller.pending == 0


# --------------------------------------------------------------------------- #
# import / export
# --------------------------------------------------------------------------- #
def test_import_map_publishes_the_report(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    text = render_sync_map(
        [MapEntry(profile_id=profile_id, key="maps/imported.bsp", sha256="a" * 64)]
    )
    stack.gateway.files["sync_map.toml"] = text.encode("utf-8")

    with qtbot.waitSignal(controller.imported, timeout=3000) as blocker:
        controller.import_map("sync_map.toml")

    report = blocker.args[0]
    assert report.imported == 1
    assert report.skipped == 0
    with qtbot.waitSignal(controller.entriesChanged, timeout=3000) as refreshed:
        controller.refresh()
    rows = refreshed.args[0]
    assert [row.key for row in rows] == ["maps/imported.bsp"]
    assert rows[0].origin is EntryOrigin.IMPORT


def test_import_syntax_error_applies_nothing(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    stack.gateway.files["broken.toml"] = b"[[files]\nkey = 'maps/a.bsp'\n"

    with qtbot.waitSignal(controller.imported, timeout=3000) as blocker:
        controller.import_map("broken.toml")

    report = blocker.args[0]
    assert report.imported == 0
    assert report.aborted is True
    assert stack.catalog.entry_rows(profile_id) == []


def test_export_map_publishes_the_report(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    stack.catalog.add_entry(
        profile_id,
        "maps/exported.bsp",
        status=EntryStatus.UPLOADED,
        sync=True,
        sha256="a" * 64,
        size=1234,
        local_path="C:/data/maps/exported.bsp",
    )

    with qtbot.waitSignal(controller.exported, timeout=3000) as blocker:
        controller.export_map("sync_map.toml")

    report = blocker.args[0]
    assert report.entries == 1
    assert len(report.sha256) == 64
    assert stack.gateway.writes  # written through the gateway, not directly


def test_export_gate_failure_emits_issues(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    stack.catalog.add_entry(profile_id, "maps/draft.bsp", status=EntryStatus.DRAFT)

    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker:
        controller.export_map("sync_map.toml")

    codes = [issue.code for issue in blocker.args[0]]
    assert "EXPORT_EMPTY" in codes
    assert stack.gateway.writes == []


# --------------------------------------------------------------------------- #
# threading contract
# --------------------------------------------------------------------------- #
def test_callbacks_run_on_the_gui_thread(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    stack.catalog.add_entry(profile_id, "maps/a.bsp")
    main_thread = QCoreApplication.instance().thread()
    seen: list[QThread] = []
    controller.entriesChanged.connect(lambda _rows: seen.append(QThread.currentThread()))

    with qtbot.waitSignal(controller.entriesChanged, timeout=3000):
        controller.refresh()

    assert seen and all(thread is main_thread for thread in seen)


def test_busy_flag_frames_the_operation(qtbot, stack, controller) -> None:
    profile_id = activate(stack)
    stack.catalog.add_entry(profile_id, "maps/a.bsp")
    states: list[bool] = []
    controller.busyChanged.connect(states.append)

    with qtbot.waitSignal(controller.entriesChanged, timeout=3000):
        controller.refresh()

    qtbot.waitUntil(lambda: states and states[-1] is False, timeout=3000)
    assert states[0] is True
    assert controller.pending == 0


def test_probe_file_is_offloaded(qtbot, controller, tmp_path) -> None:
    path = tmp_path / "blob.bin"
    path.write_bytes(b"abcdef")
    with qtbot.waitSignal(controller.probed, timeout=3000) as blocker:
        controller.probe_file(str(path))
    probe = blocker.args[0]
    assert probe.size == 6
    assert probe.sha256 == hashlib.sha256(b"abcdef").hexdigest()


# --------------------------------------------------------------------------- #
# layering gates for the modules written here
# --------------------------------------------------------------------------- #
def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            modules.add(node.module)
    return modules


def test_ui_layer_never_imports_a_backend_or_infrastructure() -> None:
    forbidden_roots = {"boto3", "botocore", "sqlite3", "tomlkit", "dotenv"}
    forbidden_prefixes = (
        "bucket_publisher.infrastructure",
        "bucket_publisher.plugins",
    )
    offenders: list[str] = []
    for path in sorted(UI_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        for module in _imported_modules(path):
            if module.split(".")[0] in forbidden_roots or module.startswith(
                forbidden_prefixes
            ):
                offenders.append(f"{path.relative_to(SRC)} -> {module}")
    assert not offenders, "\n".join(offenders)


def test_controllers_hold_no_widgets() -> None:
    """Controllers speak QtCore signals only: never QtWidgets."""
    controllers = sorted((UI_ROOT / "controllers").glob("*.py"))
    assert controllers
    offenders: list[str] = []
    for path in controllers:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("PySide6.QtWidgets"):
                        offenders.append(f"{path.name} -> {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module.startswith("PySide6.QtWidgets") or module == "PySide6.QtGui":
                    offenders.append(f"{path.name} -> {module}")
    assert not offenders, offenders
