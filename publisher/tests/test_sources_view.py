"""``SourcesView`` + ``SourcesController``: profile rows, CRUD, confirmation.

Two layers are tested separately:

* the controller against the real ``CatalogService`` over ``tests/fakes.py``
  (identity validation, active pointer, delete cascade -- with ``waitSignal``);
* the view against a signal-compatible fake controller (rendering, button
  wiring, the two-step delete confirmation, retranslate without rebuild).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QDialog

from bucket_publisher.application.catalog_service import CatalogService
from bucket_publisher.domain.models import BucketProfile
from bucket_publisher.ui.controllers.sources_controller import SourcesController
from bucket_publisher.ui.tasks import TaskRunner
from bucket_publisher.ui.views.sources import (
    _HEADER_HEIGHT,
    _ROW_HEIGHT,
    SourcesView,
)
from fakes import FakeClock, FakeConfigStore, FakeEventBus, InMemoryCatalog
from ui_fakes import FakeSourcesController, translator

PROFILE = BucketProfile(
    name="main",
    endpoint="http://127.0.0.1:9000",
    region="us-east-1",
    bucket="addons",
    path_style=True,
    id=1,
)


# --------------------------------------------------------------------------- #
# controller fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def stack() -> SimpleNamespace:
    catalog = InMemoryCatalog()
    clock = FakeClock()
    bus = FakeEventBus()
    config = FakeConfigStore()
    return SimpleNamespace(
        catalog=catalog,
        config=config,
        profiles=CatalogService(catalog, config, bus, clock),
    )


@pytest.fixture
def runner(qtbot) -> TaskRunner:
    task_runner = TaskRunner()
    yield task_runner
    assert task_runner.wait_for_done(5000)
    qtbot.waitUntil(lambda: task_runner.pending == 0, timeout=3000)


@pytest.fixture
def controller(stack: SimpleNamespace, runner: TaskRunner) -> SourcesController:
    ctrl = SourcesController(stack.profiles, runner=runner)
    yield ctrl
    ctrl.deleteLater()


# --------------------------------------------------------------------------- #
# controller
# --------------------------------------------------------------------------- #
def test_refresh_publishes_profiles_and_active_id(qtbot, stack, controller) -> None:
    profile = stack.catalog.add_profile(bucket="addons")
    stack.profiles.set_active_profile(profile.id)

    with qtbot.waitSignal(controller.profilesChanged, timeout=3000) as blocker:
        controller.refresh()

    profiles, active_id = blocker.args[0]
    assert [item.bucket for item in profiles] == ["addons"]
    assert active_id == profile.id


def test_create_profile_publishes_then_refreshes(qtbot, stack, controller) -> None:
    with qtbot.waitSignal(controller.profileSaved, timeout=3000) as saved:
        controller.create_profile("main", "http://127.0.0.1:9000", "addons", "us-east-1")

    profile = saved.args[0]
    assert profile.name == "main"
    with qtbot.waitSignal(controller.profilesChanged, timeout=3000) as refreshed:
        controller.refresh()
    assert [item.id for item in refreshed.args[0][0]] == [profile.id]


def test_create_profile_validation_issue(qtbot, stack, controller) -> None:
    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker:
        controller.create_profile("", "http://127.0.0.1:9000", "addons", "us-east-1")
    assert [issue.code for issue in blocker.args[0]] == ["PROFILE_NAME_INVALID"]
    assert stack.catalog.profiles == {}


def test_create_profile_twice_is_an_identity_conflict(qtbot, stack, controller) -> None:
    with qtbot.waitSignal(controller.profileSaved, timeout=3000):
        controller.create_profile("main", "http://127.0.0.1:9000", "addons", "us-east-1")

    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker:
        controller.create_profile("copy", "http://127.0.0.1:9000", "addons", "us-east-1")
    assert [issue.code for issue in blocker.args[0]] == ["PROFILE_IDENTITY_CONFLICT"]


def test_update_profile_renames(qtbot, stack, controller) -> None:
    profile = stack.catalog.add_profile(name="old", bucket="addons")

    with qtbot.waitSignal(controller.profileSaved, timeout=3000) as saved:
        controller.update_profile(profile.id, name="renamed")

    assert saved.args[0].name == "renamed"
    assert stack.catalog.profiles[profile.id].name == "renamed"


def test_delete_profile_publishes_and_cascades(qtbot, stack, controller) -> None:
    profile = stack.catalog.add_profile(bucket="addons")
    stack.catalog.add_entry(profile.id, "maps/a.bsp")
    stack.profiles.set_active_profile(profile.id)

    with qtbot.waitSignal(controller.profileDeleted, timeout=3000) as blocker:
        controller.delete_profile(profile.id)

    assert blocker.args[0] == profile.id
    assert stack.catalog.profiles == {}
    assert stack.config.active_profile_calls == [profile.id, None]


def test_set_active_writes_the_config(qtbot, stack, controller) -> None:
    profile = stack.catalog.add_profile(bucket="addons")

    with qtbot.waitSignal(controller.activeChanged, timeout=3000) as blocker:
        controller.set_active(profile.id)

    assert blocker.args[0] == profile.id
    assert stack.config.config.active_profile_id == profile.id


# --------------------------------------------------------------------------- #
# view rendering + wiring (fake controller)
# --------------------------------------------------------------------------- #
@pytest.fixture
def fake_controller() -> FakeSourcesController:
    return FakeSourcesController()


@pytest.fixture
def view(qtbot, fake_controller) -> SourcesView:
    widget = SourcesView(translator(), fake_controller)
    qtbot.addWidget(widget)
    widget.show()
    return widget


def test_view_renders_profiles(view) -> None:
    second = BucketProfile(
        name="backup",
        endpoint="https://s3.example.com",
        region="eu-west-1",
        bucket="addons-b",
        id=2,
    )
    view.apply_profiles([PROFILE, second], PROFILE.id)

    assert view.table.rowCount() == 2
    assert view.table.item(0, 0).text() == "main"
    assert view.table.item(0, 1).text() == "http://127.0.0.1:9000"
    assert view.table.item(0, 2).text() == "addons"
    assert view.table.item(0, 3).text() == "us-east-1"
    assert view.table.item(0, 4).text()  # active marker (translated)
    assert view.table.item(0, 0).data(0x0100) == 1  # Qt.UserRole, profile id


def test_view_shows_empty_state_then_hides_it(view) -> None:
    assert view.empty_label.isVisibleTo(view)
    view.apply_profiles([PROFILE], None)
    assert not view.empty_label.isVisible()
    view.set_busy(True)
    view.apply_profiles([], None)
    assert not view.empty_label.isVisible()  # busy beats empty
    view.set_busy(False)
    assert view.empty_label.isVisibleTo(view)


def test_view_constructible_without_controller(qtbot) -> None:
    widget = SourcesView(translator())
    qtbot.addWidget(widget)
    assert widget.controller is None
    assert widget.table.rowCount() == 0
    assert widget.table.columnCount() == 5
    assert not widget.edit_button.isEnabled()
    assert not widget.delete_button.isEnabled()


def test_view_add_button_opens_dialog(qtbot, monkeypatch, fake_controller) -> None:
    instances: list[object] = []

    class StubDialog:
        def __init__(self, translator_, controller=None, profile=None, parent=None):
            self.args = (translator_, controller, profile, parent)
            instances.append(self)

        def exec(self) -> int:
            return int(QDialog.DialogCode.Rejected)

    monkeypatch.setattr("bucket_publisher.ui.views.sources.ProfileDialog", StubDialog)
    widget = SourcesView(translator(), fake_controller)
    qtbot.addWidget(widget)
    widget.add_button.click()

    assert len(instances) == 1
    assert instances[0].args[1] is fake_controller
    assert instances[0].args[2] is None


def test_view_edit_requires_a_selection(qtbot, monkeypatch, view, fake_controller) -> None:
    instances: list[object] = []

    class StubDialog:
        def __init__(self, translator_, controller=None, profile=None, parent=None):
            self.profile = profile
            instances.append(self)

        def exec(self) -> int:
            return int(QDialog.DialogCode.Rejected)

    monkeypatch.setattr("bucket_publisher.ui.views.sources.ProfileDialog", StubDialog)
    view.apply_profiles([PROFILE], None)
    assert not view.edit_button.isEnabled()

    view.table.selectRow(0)
    assert view.edit_button.isEnabled()
    view.edit_button.click()
    assert instances and instances[0].profile == PROFILE


def test_view_delete_requires_confirmation(view, fake_controller, monkeypatch) -> None:
    view.apply_profiles([PROFILE], None)
    view.table.selectRow(0)

    monkeypatch.setattr(view, "_confirm_delete", lambda profile: False)
    view.delete_button.click()
    assert fake_controller.calls_named("delete_profile") == []

    monkeypatch.setattr(view, "_confirm_delete", lambda profile: True)
    view.delete_button.click()
    assert fake_controller.calls_named("delete_profile") == [
        ("delete_profile", (1,), {})
    ]


def test_view_activate_skips_the_active_profile(view, fake_controller) -> None:
    view.apply_profiles([PROFILE], PROFILE.id)
    view.table.selectRow(0)
    assert not view.activate_button.isEnabled()

    view.apply_profiles([PROFILE], None)
    view.table.selectRow(0)
    assert view.activate_button.isEnabled()
    view.activate_button.click()
    assert fake_controller.calls_named("set_active") == [("set_active", (1,), {})]


def test_view_shows_issues(view) -> None:
    from bucket_publisher.domain.validation import make_issue

    view.apply_profiles([PROFILE], None)
    view.show_issues((make_issue("PROFILE_IDENTITY_CONFLICT"),))
    assert view.message_label.isVisibleTo(view)
    assert view.message_label.text()
    view.show_issues(())
    assert not view.message_label.isVisible()


def test_view_bind_controller_receives_signals(qtbot, fake_controller) -> None:
    widget = SourcesView(translator())
    qtbot.addWidget(widget)
    widget.bind_controller(fake_controller)
    fake_controller.profilesChanged.emit(([PROFILE], PROFILE.id))
    assert widget.table.rowCount() == 1
    assert widget.table.item(0, 0).text() == "main"


def test_view_retranslate_keeps_widgets(qtbot, view) -> None:
    buttons = (view.add_button, view.edit_button, view.delete_button, view.activate_button)
    before = [button.text() for button in buttons]
    view.apply_profiles([PROFILE], PROFILE.id)

    english = translator("en-US")
    view.retranslate(english)

    # Same widgets, translated text (the pack now covers these keys).
    assert [button.text() for button in buttons] != before
    assert [button.text() for button in buttons] == [
        english.tr("profiles.action.add", "NEW PROFILE"),
        english.tr("profiles.action.edit", "EDIT"),
        english.tr("profiles.action.delete", "DELETE"),
        english.tr("profiles.action.activate", "SET ACTIVE"),
    ]
    assert tuple(buttons) == (
        view.add_button,
        view.edit_button,
        view.delete_button,
        view.activate_button,
    )
    headers = [view.table.horizontalHeaderItem(column).text() for column in range(5)]
    assert all(headers)
    assert all("profiles.th." not in text for text in headers)
    assert view.table.item(0, 0).text() == "main"  # rows re-rendered, data kept


# --------------------------------------------------------------------------- #
# presentation: field-sheet layout (design pass)
# --------------------------------------------------------------------------- #
def test_view_hero_card_shows_the_active_bucket(view) -> None:
    view.apply_profiles([PROFILE], PROFILE.id)

    assert view._hero.property("state") == "active"
    assert view._hero_name.text() == "main"
    assert view._hero_pill.isVisibleTo(view)
    assert view._hero_pill.text()
    assert view._hero_endpoint_value.toolTip() == PROFILE.endpoint
    assert view._hero_bucket_value.text() == "addons"
    assert view._hero_region_value.text() == "us-east-1"
    assert view._hero_path_value.text() == "ON"
    assert not view._hero_hint.isVisible()


def test_view_hero_falls_back_when_no_active_bucket(view) -> None:
    view.apply_profiles([PROFILE], None)

    assert view._hero.property("state") == "empty"
    assert view._hero_name.text() == "—"
    assert not view._hero_pill.isVisible()
    assert view._hero_hint.isVisibleTo(view)
    assert view._hero_hint.text() == "→ " + translator().tr(
        "profiles.action.activate", "SET ACTIVE"
    )
    assert view._hero_endpoint_value.text() == "—"


def test_view_ledger_is_bounded_and_marks_the_active_row(view) -> None:
    second = BucketProfile(
        name="backup",
        endpoint="https://s3.example.com",
        region="eu-west-1",
        bucket="addons-b",
        id=2,
    )
    view.apply_profiles([PROFILE, second], PROFILE.id)

    assert view.table.height() == _HEADER_HEIGHT + 2 * _ROW_HEIGHT + 2
    assert view.table.rowHeight(0) == _ROW_HEIGHT
    assert view.table.item(0, 4).font().bold()
    assert not view.table.item(1, 4).font().bold()
    assert view._profiles_meta.text() == "02"
    assert view._hero.property("state") == "active"


def test_view_retranslate_keeps_hero_and_sheet_stamps(view) -> None:
    view.apply_profiles([PROFILE], PROFILE.id)
    hero = view._hero
    english = translator("en-US")

    view.retranslate(english)

    assert view._hero is hero
    assert view._hero_name.text() == "main"
    assert view._hero_pill.text() == english.tr("profiles.active.yes", "● active")
    assert view._hero_keys[0][0].text() == english.tr(
        "profiles.th.endpoint", "ENDPOINT"
    )
    assert view._hero_keys[3][0].text() == english.tr(
        "profile.field.path_style", "path-style"
    )


def test_profile_dialog_sheet_layout_and_inline_banner(qtbot) -> None:
    from bucket_publisher.domain.validation import make_issue
    from bucket_publisher.ui.dialogs.profile_dialog import ProfileDialog

    controller = FakeSourcesController()
    dialog = ProfileDialog(translator(), controller)
    qtbot.addWidget(dialog)
    assert dialog.objectName() == "profilesDialog"
    assert dialog.error_bar.isHidden()
    assert dialog.save_button.isEnabled()

    dialog.save_button.click()
    assert not dialog.save_button.isEnabled()
    controller.errorOccurred.emit((make_issue("PROFILE_NAME_INVALID"),))

    assert dialog.error_bar.isVisibleTo(dialog)
    assert dialog.error_label.isVisibleTo(dialog)
    assert dialog.error_label.text()
    assert dialog.save_button.isEnabled()
