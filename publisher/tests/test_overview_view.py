"""Overview dashboard: controller contract + view rendering.

The controller is exercised through the real ``CatalogService`` /
``EntryService`` over ``tests/fakes.py`` (in-memory catalog, fake clock, fake
config, fake bus) and a real ``TaskRunner``; results are awaited with
``qtbot.waitSignal`` -- no sleeps.  The view gets a signal-compatible fake
controller so widget behaviour can be asserted without any service or thread.
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QAbstractButton, QLabel, QProgressBar

from bucket_publisher.application.catalog_service import CatalogService
from bucket_publisher.application.entry_service import EntryService
from bucket_publisher.domain.errors import StorageError
from bucket_publisher.domain.models import (
    BucketProfile,
    DegradedCode,
    EntryStatus,
    ObjectRecord,
    ProfileCapability,
)
from bucket_publisher.domain.validation import make_issue
from bucket_publisher.ui.controllers.overview_controller import (
    PROBE_STALE_SECONDS,
    OverviewController,
    OverviewSnapshot,
)
from bucket_publisher.ui.tasks import TaskRunner
from bucket_publisher.ui.views.overview import OverviewView
from fakes import FakeClock, FakeConfigStore, FakeEventBus, InMemoryCatalog
from ui_fakes import make_entry, translator


# --------------------------------------------------------------------------- #
# fixtures / helpers
# --------------------------------------------------------------------------- #
class FakeOverviewController(QObject):
    """Signal-compatible stand-in for ``OverviewController`` (view tests)."""

    snapshotReady = Signal(object)
    errorOccurred = Signal(object)
    busyChanged = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.refresh_calls = 0

    def refresh(self) -> None:
        self.refresh_calls += 1


def make_profile() -> BucketProfile:
    return BucketProfile(
        name="stage-mirror",
        endpoint="http://127.0.0.1:9000",
        bucket="addons",
        region="ap-east-1",
        path_style=True,
        id=7,
    )


def make_snapshot(
    *,
    profile: BucketProfile | None = None,
    counts: dict[EntryStatus, int] | None = None,
    recent: tuple = (),
    total_entries: int = 0,
    capability: ProfileCapability | None = None,
    object_count: int = 0,
    last_seen: datetime | None = None,
    read_at: datetime | None = None,
) -> OverviewSnapshot:
    return OverviewSnapshot(
        profile=profile,
        counts=counts or {},
        recent=tuple(recent),
        total_entries=total_entries,
        capability=capability,
        object_count=object_count,
        last_seen=last_seen,
        read_at=read_at,
    )


def make_capability(
    *,
    probed_at: datetime = datetime(2026, 1, 2, 3, 0, 0, tzinfo=timezone.utc),
    s3_standard: bool = True,
    degraded_codes: tuple[str, ...] = (),
    profile_id: int = 7,
) -> ProfileCapability:
    return ProfileCapability(
        profile_id=profile_id,
        probed_at=probed_at,
        s3_standard=s3_standard,
        sha256_single_put=True,
        sha256_multipart_part=True,
        multipart=True,
        probe_version=1,
        degraded_codes=degraded_codes,
    )


@pytest.fixture
def stack() -> SimpleNamespace:
    catalog = InMemoryCatalog()
    clock = FakeClock()
    bus = FakeEventBus()
    config = FakeConfigStore()
    return SimpleNamespace(
        catalog=catalog,
        clock=clock,
        bus=bus,
        config=config,
        profiles=CatalogService(catalog, config, bus, clock),
        entries=EntryService(catalog, bus, clock),
    )


@pytest.fixture
def runner(qtbot) -> TaskRunner:
    task_runner = TaskRunner()
    yield task_runner
    assert task_runner.wait_for_done(5000)
    qtbot.waitUntil(lambda: task_runner.pending == 0, timeout=3000)


@pytest.fixture
def controller(stack: SimpleNamespace, runner: TaskRunner) -> OverviewController:
    ctrl = OverviewController(stack.profiles, stack.entries, runner=runner)
    yield ctrl
    ctrl.deleteLater()


@pytest.fixture
def fake_controller() -> FakeOverviewController:
    return FakeOverviewController()


@pytest.fixture
def view(qtbot, fake_controller: FakeOverviewController) -> OverviewView:
    widget = OverviewView(translator(), fake_controller)
    qtbot.addWidget(widget)
    widget.show()
    return widget


# --------------------------------------------------------------------------- #
# controller
# --------------------------------------------------------------------------- #
def test_controller_reads_active_profile_counts_and_recent(
    qtbot, stack: SimpleNamespace, controller: OverviewController
) -> None:
    profile = stack.catalog.add_profile(
        name="stage-mirror", bucket="addons", region="ap-east-1"
    )
    stack.profiles.set_active_profile(profile.id)
    for index in range(7):
        stack.catalog.add_entry(profile.id, f"maps/level{index}.bsp")
    stack.catalog.add_entry(
        profile.id, "maps/boss.bsp", status=EntryStatus.UPLOADED
    )

    with qtbot.waitSignal(controller.snapshotReady, timeout=3000) as blocker:
        controller.refresh()

    snapshot = blocker.args[0]
    assert isinstance(snapshot, OverviewSnapshot)
    assert snapshot.profile is not None
    assert snapshot.profile.id == profile.id
    assert snapshot.count(EntryStatus.DRAFT) == 7
    assert snapshot.count(EntryStatus.UPLOADED) == 1
    assert snapshot.count(EntryStatus.FAILED) == 0
    assert snapshot.pending == 7  # drafts + failed retries, derived in-memory
    assert snapshot.uploaded == 1
    assert snapshot.failed == 0
    assert snapshot.total_entries == 8
    assert len(snapshot.recent) == 5  # dashboard row budget


def test_controller_without_active_profile_is_an_empty_snapshot(
    qtbot, controller: OverviewController
) -> None:
    with qtbot.waitSignal(controller.snapshotReady, timeout=3000) as blocker:
        controller.refresh()

    snapshot = blocker.args[0]
    assert snapshot.profile is None
    assert snapshot.counts == {}
    assert snapshot.recent == ()
    assert snapshot.total_entries == 0


def test_controller_reads_capability_and_object_cache_in_one_snapshot(
    qtbot, stack: SimpleNamespace, runner: TaskRunner
) -> None:
    profile = stack.catalog.add_profile(
        name="stage-mirror", bucket="addons", region="ap-east-1"
    )
    stack.profiles.set_active_profile(profile.id)
    pid = int(profile.id)
    probed = stack.clock.now() - timedelta(hours=3)
    seen = stack.clock.now() - timedelta(minutes=10)
    stack.catalog.write(
        lambda session: session.capabilities.replace(
            make_capability(probed_at=probed, profile_id=pid),
            expected_revision=None,
        )
    )
    stack.catalog.write(
        lambda session: session.objects.insert(
            ObjectRecord(profile_id=pid, key="maps/a.vpk", last_seen_at=seen),
            now=stack.clock.now(),
        )
    )
    ctrl = OverviewController(
        stack.profiles, stack.entries, runner=runner, clock=stack.clock
    )
    try:
        with qtbot.waitSignal(ctrl.snapshotReady, timeout=3000) as blocker:
            ctrl.refresh()
    finally:
        ctrl.deleteLater()

    snapshot = blocker.args[0]
    assert snapshot.capability is not None
    assert snapshot.capability.profile_id == pid
    assert snapshot.has_capability is True
    assert snapshot.s3_degraded is False
    assert snapshot.object_count == 1
    assert snapshot.last_seen == seen
    assert snapshot.read_at == stack.clock.now()
    assert snapshot.probe_age_seconds() == 3 * 3600
    assert snapshot.object_age_seconds() == 10 * 60


def test_snapshot_without_a_capability_row_has_no_probe_reading() -> None:
    snapshot = make_snapshot(profile=make_profile())

    assert snapshot.has_capability is False
    assert snapshot.degraded_codes == ()
    assert snapshot.s3_degraded is False
    assert snapshot.probe_age_seconds() is None
    assert snapshot.object_age_seconds() is None


def test_controller_maps_a_service_failure_to_validation_issues(
    qtbot, monkeypatch, stack: SimpleNamespace, controller: OverviewController
) -> None:
    profile = stack.catalog.add_profile(name="stage-mirror")
    stack.profiles.set_active_profile(profile.id)

    def boom(*_args: object, **_kwargs: object):
        raise StorageError("catalog read failed", code="STORE_IO")

    monkeypatch.setattr(stack.entries, "list_entries", boom)

    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker:
        controller.refresh()

    issue = blocker.args[0][0]
    assert issue.code == "STORE_IO"
    assert issue.message_key


def test_controller_module_is_qtcore_only_and_backend_free() -> None:
    path = Path(__file__).resolve().parents[1] / (
        "src/bucket_publisher/ui/controllers/overview_controller.py"
    )
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)

    assert "PySide6.QtCore" in imported
    assert not any(name.startswith("PySide6.QtWidgets") for name in imported)
    assert not any(name.startswith("PySide6.QtGui") for name in imported)
    assert not any(
        name in {"sqlite3", "boto3", "botocore", "tomlkit"} for name in imported
    )


# --------------------------------------------------------------------------- #
# view: rendering
# --------------------------------------------------------------------------- #
def test_view_renders_an_active_bucket_snapshot(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    zh = translator()
    profile = make_profile()
    recent = (
        make_entry(1, "maps/a.bsp", dest="l4d2/addons/a.bsp"),
        make_entry(
            2,
            "maps/b.bsp",
            dest="l4d2/addons/b.bsp",
            status=EntryStatus.UPLOADED,
        ),
    )
    fake_controller.snapshotReady.emit(
        make_snapshot(
            profile=profile,
            counts={
                EntryStatus.DRAFT: 4,
                EntryStatus.UPLOADED: 2,
                EntryStatus.FAILED: 1,
                EntryStatus.DISABLED: 3,
            },
            recent=recent,
            total_entries=10,
        )
    )

    assert view.hero_name.text() == "stage-mirror"
    assert view._hero_cells["endpoint"].value.text() == "http://127.0.0.1:9000"
    assert view._hero_cells["bucket"].value.text() == "addons"
    assert view._hero_cells["region"].value.text() == "ap-east-1"
    assert view._hero_cells["path_style"].value.text() == "PATH"
    assert view.hero_state.text() == zh.tr("overview.hero.active", "ACTIVE")

    assert not view.hero_cta.isVisibleTo(view)
    assert view.stats.isVisibleTo(view)
    assert view.recent_panel.isVisibleTo(view)
    assert view._tiles[EntryStatus.DRAFT].value.text() == "4"
    assert view._tiles[EntryStatus.UPLOADED].value.text() == "2"
    assert view._tiles[EntryStatus.FAILED].value.text() == "1"
    assert view._tiles[EntryStatus.DISABLED].value.text() == "3"
    assert view._tiles[EntryStatus.UPLOADED].property("tone") == "lime"
    assert view._tiles[EntryStatus.FAILED].property("tone") == "signal"

    first, second = view.recent_rows[0], view.recent_rows[1]
    assert first.isVisibleTo(view)
    assert first.entry_key == "maps/a.bsp"
    assert first.pill.text() == zh.tr("entries.status.draft", "DRAFT")
    assert second.pill.text() == zh.tr("entries.status.uploaded", "UPLOADED")
    assert not view.recent_rows[2].isVisibleTo(view)
    assert not view.recent_empty.isVisibleTo(view)


def test_view_renders_the_empty_state_without_a_profile(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    fake_controller.snapshotReady.emit(make_snapshot(profile=None))

    assert view.hero.isVisibleTo(view)
    assert view.hero_name.text() == view._translator.tr(
        "overview.empty.title", "NO ACTIVE BUCKET"
    )
    assert view.hero_cta.text()
    assert view.hero_cta.isVisibleTo(view)
    assert view.hero_note.isVisibleTo(view)
    assert view.hero_note.text()
    assert view.hero_state.text() == view._translator.tr(
        "overview.hero.empty", "NO PROFILE"
    )
    assert all(
        view._hero_cells[attribute].value.text() == "\u2014"
        for attribute in ("endpoint", "bucket", "region", "path_style")
    )
    assert not view.stats.isVisibleTo(view)
    assert not view.kpis.isVisibleTo(view)
    assert not view.sources_strip.isVisibleTo(view)
    assert not view.sources_note.isVisibleTo(view)
    assert not view.split.isVisibleTo(view)
    assert not view.queue_panel.isVisibleTo(view)
    assert not view.quick_strip.isVisibleTo(view)
    assert not view.recent_panel.isVisibleTo(view)
    assert all(not row.isVisibleTo(view) for row in view.recent_rows)


def test_view_updates_from_recent_rows_to_the_empty_ledger(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    profile = make_profile()
    fake_controller.snapshotReady.emit(
        make_snapshot(
            profile=profile,
            counts={EntryStatus.DRAFT: 1},
            recent=(make_entry(1, "maps/a.bsp"),),
            total_entries=1,
        )
    )
    assert view.recent_rows[0].isVisibleTo(view)

    fake_controller.snapshotReady.emit(
        make_snapshot(profile=profile, counts={}, recent=(), total_entries=0)
    )
    assert not view.recent_rows[0].isVisibleTo(view)
    assert view.recent_empty.isVisibleTo(view)
    assert view.recent_head.meta_label.text() == view._translator.tr(
        "overview.recent.meta", "LAST {count}", count=0
    )


# --------------------------------------------------------------------------- #
# view: KPI row / sources strip / queue snapshot
# --------------------------------------------------------------------------- #
def test_kpi_row_derives_pending_and_uploaded_from_the_snapshot(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    zh = translator()
    fake_controller.snapshotReady.emit(
        make_snapshot(
            profile=make_profile(),
            counts={
                EntryStatus.DRAFT: 4,
                EntryStatus.UPLOADED: 2,
                EntryStatus.FAILED: 1,
                EntryStatus.DISABLED: 3,
            },
            total_entries=10,
        )
    )

    assert view.kpis.isVisibleTo(view)
    pending = view._kpi["pending"]
    assert pending.value.text() == "5"  # drafts + failed retries
    assert pending.meta.text() == zh.tr(
        "overview.kpi.pending.meta",
        "{draft} DRAFT \u00b7 {failed} FAILED",
        draft=4,
        failed=1,
    )
    assert pending.property("tone") == "signal"
    uploaded = view._kpi["uploaded"]
    assert uploaded.value.text() == "2"
    assert uploaded.meta.text() == zh.tr(
        "overview.kpi.uploaded.meta",
        "{uploaded} / {total} IN LEDGER",
        uploaded=2,
        total=10,
    )
    assert uploaded.property("tone") == "lime"


def test_sources_strip_keeps_placeholders_visually_disabled(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    zh = translator()
    fake_controller.snapshotReady.emit(make_snapshot(profile=make_profile()))

    assert view.sources_strip.isVisibleTo(view)
    assert set(view._source_tiles) == {"local", "folder", "tar", "workshop"}
    local = view._source_tiles["local"]
    assert local.property("state") == "live"
    assert local.chip.text() == zh.tr("overview.sources.active", "ACTIVE")
    for source_id in ("folder", "tar", "workshop"):
        tile = view._source_tiles[source_id]
        assert tile.property("state") == "soon"
        assert tile.chip.text() == zh.tr(
            "overview.sources.soon", "COMING SOON"
        )
        assert tile.toolTip()
    # The strip is informational only: no button, no clickable fake action.
    assert view.sources_strip.findChildren(QAbstractButton) == []
    assert view.sources_note.text() == zh.tr(
        "overview.sources.note",
        "Local files is the only live source; the others are "
        "placeholders and create no uploads.",
    )


def test_queue_panel_is_ledger_only_and_opens_upload(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    emitted: list[str] = []
    view.uploadRequested.connect(lambda: emitted.append("upload"))
    fake_controller.snapshotReady.emit(
        make_snapshot(
            profile=make_profile(),
            counts={EntryStatus.DRAFT: 3, EntryStatus.FAILED: 2},
            total_entries=5,
        )
    )

    assert view.queue_panel.isVisibleTo(view)
    assert view.queue_values["pending"].text() == "5"
    assert view.queue_values["failed"].text() == "2"
    assert view.queue_values["pending"].property("tone") == "signal"
    # No fabricated jobs or percentages: counts and a note only.
    assert view.queue_panel.findChildren(QProgressBar) == []
    assert not any(
        "%" in label.text()
        for label in view.queue_panel.findChildren(QLabel)
    )

    view.queue_open.click()
    assert emitted == ["upload"]
    assert fake_controller.refresh_calls == 0


def test_s3_and_cache_never_fake_a_connected_or_hit_reading(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    zh = translator()
    fake_controller.snapshotReady.emit(
        make_snapshot(
            profile=make_profile(),
            counts={EntryStatus.UPLOADED: 1},
            total_entries=1,
        )
    )

    assert view._kpi["s3"].value.text() == zh.tr(
        "overview.kpi.s3.value", "NOT PROBED"
    )
    assert view._kpi["s3"].meta.text() == zh.tr(
        "overview.kpi.s3.meta",
        "No connection probe is wired into this build.",
    )
    assert view._kpi["cache"].value.text() == "\u2014"
    assert view._kpi["cache"].meta.text() == zh.tr(
        "overview.kpi.cache.meta", "No catalog cache refresh yet."
    )
    page_text = " ".join(
        label.text().upper() for label in view.findChildren(QLabel)
    )
    assert "CONNECTED" not in page_text
    assert "ONLINE" not in page_text


def test_s3_kpi_shows_ok_and_probe_age_from_the_persisted_snapshot(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    zh = translator()
    probed = datetime(2026, 1, 2, 3, 0, 0, tzinfo=timezone.utc)
    fake_controller.snapshotReady.emit(
        make_snapshot(
            profile=make_profile(),
            capability=make_capability(probed_at=probed),
            read_at=probed + timedelta(minutes=5),
        )
    )

    s3 = view._kpi["s3"]
    assert s3.value.text() == zh.tr("overview.kpi.s3.value.ok", "S3 \u00b7 OK")
    assert s3.meta.text() == zh.tr(
        "overview.kpi.s3.meta.probed",
        "PROBED {age}",
        age=zh.tr("overview.age.minutes", "{count} MIN AGO", count=5),
    )
    assert s3.property("tone") == "lime"


def test_s3_kpi_shows_degraded_codes_and_a_stale_marker(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    zh = translator()
    probed = datetime(2026, 1, 2, 3, 0, 0, tzinfo=timezone.utc)
    code = DegradedCode.CHECKSUM_MULTIPART_UNSUPPORTED.value
    stale_at = probed + timedelta(seconds=PROBE_STALE_SECONDS + 60)
    fake_controller.snapshotReady.emit(
        make_snapshot(
            profile=make_profile(),
            capability=make_capability(probed_at=probed, degraded_codes=(code,)),
            read_at=stale_at,
        )
    )

    s3 = view._kpi["s3"]
    assert s3.value.text() == zh.tr(
        "overview.kpi.s3.value.degraded", "S3 \u00b7 DEGRADED"
    )
    expected = zh.tr(
        "overview.kpi.s3.meta.degraded",
        "{codes} \u00b7 PROBED {age}",
        codes=code,
        age=zh.tr("overview.age.days", "{count} D AGO", count=7),
    )
    assert s3.meta.text() == f"{expected} \u00b7 {zh.tr('overview.kpi.s3.stale', 'STALE')}"
    assert s3.property("tone") == "signal"
    # An old probe is marked stale but never upgraded to a "connected" claim.
    page_text = " ".join(
        label.text().upper() for label in view.findChildren(QLabel)
    )
    assert "CONNECTED" not in page_text
    assert "ONLINE" not in page_text


def test_s3_kpi_degrades_a_non_standard_probe_without_child_codes(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    zh = translator()
    probed = datetime(2026, 1, 2, 3, 0, 0, tzinfo=timezone.utc)
    fake_controller.snapshotReady.emit(
        make_snapshot(
            profile=make_profile(),
            capability=make_capability(probed_at=probed, s3_standard=False),
            read_at=probed,
        )
    )

    s3 = view._kpi["s3"]
    assert s3.value.text() == zh.tr(
        "overview.kpi.s3.value.degraded", "S3 \u00b7 DEGRADED"
    )
    assert s3.meta.text() == zh.tr(
        "overview.kpi.s3.meta.standard",
        "NOT S3-STANDARD \u00b7 PROBED {age}",
        age=zh.tr("overview.age.just_now", "JUST NOW"),
    )


def test_cache_kpi_shows_object_count_and_last_seen(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    zh = translator()
    read_at = datetime(2026, 1, 2, 3, 0, 0, tzinfo=timezone.utc)
    fake_controller.snapshotReady.emit(
        make_snapshot(
            profile=make_profile(),
            object_count=3,
            last_seen=read_at - timedelta(hours=2),
            read_at=read_at,
        )
    )

    cache = view._kpi["cache"]
    assert cache.value.text() == "3"
    assert cache.meta.text() == zh.tr(
        "overview.kpi.cache.meta.seen",
        "LAST SEEN {age}",
        age=zh.tr("overview.age.hours", "{count} H AGO", count=2),
    )
    assert cache.property("tone") == "plain"
    # Count + last-seen only: no fabricated hit-rate percentage on the page.
    assert not any(
        "%" in label.text() for label in view.kpis.findChildren(QLabel)
    )


def test_quick_actions_emit_intent_signals_only(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    emitted: list[str] = []
    view.addEntryRequested.connect(lambda: emitted.append("add"))
    view.uploadRequested.connect(lambda: emitted.append("upload"))
    view.bucketsRequested.connect(lambda: emitted.append("buckets"))
    view.exportRequested.connect(lambda: emitted.append("export"))

    for kind in ("add", "upload", "buckets", "export"):
        view._quick[kind].click()

    assert emitted == ["add", "upload", "buckets", "export"]
    assert fake_controller.refresh_calls == 0  # no service call from the strip


def test_hero_cta_requests_the_buckets_page(view: OverviewView) -> None:
    emitted: list[str] = []
    view.bucketsRequested.connect(lambda: emitted.append("buckets"))
    view.hero_cta.click()
    assert emitted == ["buckets"]


def test_refresh_button_and_on_enter_ask_the_controller(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    view.refresh_button.click()
    assert fake_controller.refresh_calls == 1

    view.on_enter()
    assert fake_controller.refresh_calls == 2


def test_busy_and_issue_banner_states(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    fake_controller.busyChanged.emit(True)
    assert view.busy.isVisibleTo(view)
    assert not view.refresh_button.isEnabled()

    fake_controller.busyChanged.emit(False)
    assert not view.busy.isVisibleTo(view)
    assert view.refresh_button.isEnabled()

    fake_controller.errorOccurred.emit((make_issue("STORE_IO"),))
    assert view.banner.isVisibleTo(view)
    assert view.banner.text_label.text() == translator().tr(
        "store.io", "The catalog could not be read or written."
    )

    fake_controller.errorOccurred.emit(())
    assert not view.banner.isVisible()


def test_constructible_without_a_controller(qtbot) -> None:
    widget = OverviewView(translator())
    qtbot.addWidget(widget)
    widget.show()

    assert widget.controller is None
    assert widget.hero.isVisibleTo(widget)
    assert widget.hero_cta.isVisibleTo(widget)
    assert not widget.stats.isVisibleTo(widget)


# --------------------------------------------------------------------------- #
# view: i18n
# --------------------------------------------------------------------------- #
def test_retranslate_swaps_text_and_keeps_every_widget(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    zh = translator()
    en = translator("en-US")
    fake_controller.snapshotReady.emit(
        make_snapshot(
            profile=make_profile(),
            counts={EntryStatus.DRAFT: 2},
            recent=(make_entry(1, "maps/a.bsp"),),
            total_entries=2,
        )
    )
    widgets = (
        view.hero,
        view.hero_name,
        view.hero_cta,
        view.stats,
        view.quick_strip,
        view.recent_panel,
        view.recent_rows[0],
        view._quick["add"],
        view._tiles[EntryStatus.DRAFT],
    )
    before_title = view.title.text()
    before_add = view._quick["add"].title_label.text()

    view.retranslate(en)

    assert [id(widget) for widget in widgets] == [
        id(view.hero),
        id(view.hero_name),
        id(view.hero_cta),
        id(view.stats),
        id(view.quick_strip),
        id(view.recent_panel),
        id(view.recent_rows[0]),
        id(view._quick["add"]),
        id(view._tiles[EntryStatus.DRAFT]),
    ]
    assert view.title.text() == en.tr("page.overview.title", "OVERVIEW")
    assert view.title.text() != before_title
    assert view._quick["add"].title_label.text() == en.tr(
        "entries.action.add", "NEW ENTRY"
    )
    assert view._quick["add"].title_label.text() != before_add
    assert view._quick["buckets"].title_label.text() == en.tr(
        "nav.sources", "BUCKETS"
    )
    assert view.foot.text() == en.tr(
        "overview.foot", "SNAPSHOT ONLY \u00b7 NO NETWORK \u00b7 REFRESH ON ENTER"
    )
    assert view._kpi["s3"].value.text() == en.tr(
        "overview.kpi.s3.value", "NOT PROBED"
    )
    assert view.sources_head.title_label.text() == en.tr(
        "overview.section.sources", "SOURCES"
    )
    assert view.queue_open.text() == en.tr(
        "overview.queue.open", "OPEN UPLOAD \u2192"
    )
    # The pinned snapshot is re-rendered, not dropped.
    assert view.hero_name.text() == "stage-mirror"
    assert view._tiles[EntryStatus.DRAFT].value.text() == "2"
    assert zh.tr("entries.status.draft", "DRAFT") != en.tr(
        "entries.status.draft", "DRAFT"
    )


def test_retranslate_keeps_the_error_banner_readable(
    view: OverviewView, fake_controller: FakeOverviewController
) -> None:
    fake_controller.errorOccurred.emit((make_issue("PROFILE_REQUIRED"),))
    view.retranslate(translator("en-US"))
    assert view.banner.isVisibleTo(view)
    assert view.banner.text_label.text()
