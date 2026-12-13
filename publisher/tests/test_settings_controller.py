"""``SettingsController``: the export half of the settings page.

The M1 settings page itself is the lead's composition job; this module proves
the controller contract it will mount (snapshot, preview, export) with the real
``CatalogService``/``ExportService`` over ``tests/fakes.py``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from bucket_publisher.application.catalog_service import CatalogService
from bucket_publisher.application.export_service import ExportService
from bucket_publisher.domain.models import EntryStatus
from bucket_publisher.ui.controllers.settings_controller import SettingsController
from bucket_publisher.ui.tasks import TaskRunner
from fakes import (
    FakeClock,
    FakeConfigStore,
    FakeEventBus,
    FakeSyncMapGateway,
    InMemoryCatalog,
)


@pytest.fixture
def stack() -> SimpleNamespace:
    catalog = InMemoryCatalog()
    clock = FakeClock()
    bus = FakeEventBus()
    config = FakeConfigStore()
    gateway = FakeSyncMapGateway()
    return SimpleNamespace(
        catalog=catalog,
        config=config,
        gateway=gateway,
        clock=clock,
        profiles=CatalogService(catalog, config, bus, clock),
        exporter=ExportService(
            catalog, config, bus, clock, gateway, path_exists=lambda _path: True
        ),
    )


@pytest.fixture
def runner(qtbot) -> TaskRunner:
    task_runner = TaskRunner()
    yield task_runner
    assert task_runner.wait_for_done(5000)
    qtbot.waitUntil(lambda: task_runner.pending == 0, timeout=3000)


@pytest.fixture
def controller(stack: SimpleNamespace, runner: TaskRunner) -> SettingsController:
    ctrl = SettingsController(stack.profiles, stack.exporter, runner=runner)
    yield ctrl
    ctrl.deleteLater()


def test_load_without_profile_is_empty(qtbot, controller) -> None:
    with qtbot.waitSignal(controller.settingsLoaded, timeout=3000) as blocker:
        controller.load()
    snapshot = blocker.args[0]
    assert snapshot.profile is None
    assert snapshot.total == 0


def test_load_reports_the_active_profile_and_counts(qtbot, stack, controller) -> None:
    profile = stack.catalog.add_profile(bucket="addons")
    stack.profiles.set_active_profile(profile.id)
    stack.catalog.add_entry(profile.id, "maps/a.bsp")
    stack.catalog.add_entry(profile.id, "maps/b.bsp", status=EntryStatus.UPLOADED)

    with qtbot.waitSignal(controller.settingsLoaded, timeout=3000) as blocker:
        controller.load()

    snapshot = blocker.args[0]
    assert snapshot.profile.id == profile.id
    assert snapshot.counts[EntryStatus.DRAFT] == 1
    assert snapshot.counts[EntryStatus.UPLOADED] == 1
    assert snapshot.total == 2


def test_preview_export_is_read_only(qtbot, stack, controller) -> None:
    profile = stack.catalog.add_profile(bucket="addons")
    stack.profiles.set_active_profile(profile.id)
    stack.catalog.add_entry(
        profile.id,
        "maps/a.bsp",
        status=EntryStatus.UPLOADED,
        sync=True,
        sha256="a" * 64,
        size=10,
        local_path="C:/data/maps/a.bsp",
    )

    with qtbot.waitSignal(controller.exportPreviewed, timeout=3000) as blocker:
        controller.preview_export()

    plan = blocker.args[0]
    assert plan.entries
    assert stack.gateway.writes == []  # nothing written by a preview


def test_export_now_writes_through_the_gateway(qtbot, stack, controller) -> None:
    profile = stack.catalog.add_profile(bucket="addons")
    stack.profiles.set_active_profile(profile.id)
    stack.catalog.add_entry(
        profile.id,
        "maps/a.bsp",
        status=EntryStatus.UPLOADED,
        sync=True,
        sha256="a" * 64,
        size=10,
        local_path="C:/data/maps/a.bsp",
    )

    with qtbot.waitSignal(controller.exportFinished, timeout=3000) as blocker:
        controller.export_now("sync_map.toml")

    report = blocker.args[0]
    assert report.entries == 1
    assert len(report.sha256) == 64
    assert stack.gateway.writes


def test_export_without_profile_emits_issue(qtbot, controller) -> None:
    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker:
        controller.export_now("sync_map.toml")
    assert [issue.code for issue in blocker.args[0]] == ["PROFILE_REQUIRED"]
