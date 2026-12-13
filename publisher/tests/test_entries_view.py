"""``EntriesView``: rendering, toolbar wiring and the empty/busy states.

The page is driven through its own widgets (``click()``, ``setText``) with a
signal-compatible fake controller; the dialogs are stubbed so no test blocks on
a modal ``exec()``.
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QWidget

from bucket_publisher.domain.models import EntryStatus
from bucket_publisher.domain.validation import make_issue
from bucket_publisher.ui.controllers.entries_controller import EntryFilter
from bucket_publisher.ui.models.entries_model import Column
from bucket_publisher.ui.views.entries import EntriesView, StatusPillDelegate
from ui_fakes import FakeEntriesController, make_entry, translator


@pytest.fixture
def fake_controller() -> FakeEntriesController:
    return FakeEntriesController()


@pytest.fixture
def view(qtbot, fake_controller) -> EntriesView:
    widget = EntriesView(translator(), fake_controller)
    qtbot.addWidget(widget)
    widget.show()
    return widget


class StubDialog:
    """Minimal replacement for EntryDialog / ImportDialog."""

    instances: list["StubDialog"] = []

    def __init__(self, translator_, controller=None, entry=None, parent=None):
        self.args = (translator_, controller, entry, parent)
        StubDialog.instances.append(self)

    def exec(self) -> int:
        return int(QDialog.DialogCode.Rejected)


def test_empty_state_on_a_fresh_page(view) -> None:
    assert view.model.rowCount() == 0
    assert view.empty_card.isVisibleTo(view)
    assert not view.table.isVisibleTo(view)
    assert not view.busy.isVisibleTo(view)


def test_apply_rows_renders_the_table(view) -> None:
    rows = [
        make_entry(1, "maps/a.bsp"),
        make_entry(2, "maps/b.bsp", status=EntryStatus.UPLOADED),
    ]
    view.apply_rows(rows)

    assert view.model.rowCount() == 2
    assert view.table.isVisibleTo(view)
    assert not view.empty_card.isVisibleTo(view)
    assert view.model.data(view.model.index(0, 0)) == "maps/a.bsp"


def test_busy_indicator_owns_the_empty_state(qtbot, view) -> None:
    view.apply_rows([])
    view.set_busy(True)
    assert view.busy.isVisibleTo(view)
    assert not view.empty_card.isVisibleTo(view)

    view.set_busy(False)
    assert not view.busy.isVisibleTo(view)
    assert view.empty_card.isVisibleTo(view)


def test_search_line_refreshes_with_a_filter(view, fake_controller) -> None:
    view.search_edit.setText("hotel")

    calls = fake_controller.calls_named("refresh")
    assert calls
    entry_filter = calls[-1][1][0]
    assert isinstance(entry_filter, EntryFilter)
    assert entry_filter.search == "hotel"


def test_status_combo_refreshes_with_a_status(view, fake_controller) -> None:
    view.status_combo.setCurrentIndex(1)  # DRAFT (index 0 is "all statuses")

    calls = fake_controller.calls_named("refresh")
    assert calls
    assert calls[-1][1][0].status is EntryStatus.DRAFT


def test_add_button_opens_the_entry_dialog(qtbot, monkeypatch, fake_controller) -> None:
    StubDialog.instances = []
    monkeypatch.setattr("bucket_publisher.ui.views.entries.EntryDialog", StubDialog)
    widget = EntriesView(translator(), fake_controller)
    qtbot.addWidget(widget)

    widget.add_button.click()

    assert len(StubDialog.instances) == 1
    assert StubDialog.instances[0].args[1] is fake_controller


def test_import_button_opens_the_import_dialog(qtbot, monkeypatch, fake_controller) -> None:
    StubDialog.instances = []
    monkeypatch.setattr("bucket_publisher.ui.views.entries.ImportDialog", StubDialog)
    widget = EntriesView(translator(), fake_controller)
    qtbot.addWidget(widget)

    widget.import_button.click()

    assert len(StubDialog.instances) == 1
    assert StubDialog.instances[0].args[1] is fake_controller


def test_export_button_asks_for_a_path_and_exports(view, fake_controller, monkeypatch) -> None:
    monkeypatch.setattr(view, "_ask_export_path", lambda: "C:/out/sync_map.toml")
    view.export_button.click()
    assert fake_controller.calls_named("export_map") == [
        ("export_map", ("C:/out/sync_map.toml",), {})
    ]


def test_export_cancel_calls_nothing(view, fake_controller, monkeypatch) -> None:
    monkeypatch.setattr(view, "_ask_export_path", lambda: None)
    view.export_button.click()
    assert fake_controller.calls_named("export_map") == []


def test_delete_uses_selection_and_confirmation(view, fake_controller, monkeypatch) -> None:
    view.apply_rows([make_entry(3), make_entry(4, "maps/b.bsp")])
    view.table.selectRow(0)
    assert view.delete_button.isEnabled()
    assert view.selected_entry_ids() == [3]

    monkeypatch.setattr(view, "_confirm_delete", lambda count: False)
    view.delete_button.click()
    assert fake_controller.calls_named("delete_entries") == []

    monkeypatch.setattr(view, "_confirm_delete", lambda count: True)
    view.delete_button.click()
    assert fake_controller.calls_named("delete_entries") == [
        ("delete_entries", ([3],), {})
    ]


def test_delete_without_selection_is_a_no_op(view, fake_controller, monkeypatch) -> None:
    view.apply_rows([make_entry(3)])
    assert not view.delete_button.isEnabled()
    monkeypatch.setattr(view, "_confirm_delete", lambda count: True)
    view.delete_button.click()
    assert fake_controller.calls_named("delete_entries") == []


def test_clicking_the_sync_checkbox_reaches_the_controller(
    qtbot, view, fake_controller
) -> None:
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest

    from bucket_publisher.ui.models.entries_model import Column

    view.apply_rows([make_entry(8, "maps/a.bsp", sync=True)])
    index = view.model.index(0, int(Column.SYNC))
    cell = view.table.visualRect(index)
    # The native check indicator sits at the left edge of the SYNC cell.
    QTest.mouseClick(
        view.table.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        cell.topLeft() + QPoint(8, cell.height() // 2),
    )
    assert fake_controller.calls_named("set_sync") == [("set_sync", (8, False), {})]


def test_show_issues_and_clear(view) -> None:
    view.show_issues((make_issue("KEY_EMPTY"),))
    assert view.message_label.isVisibleTo(view)
    assert view.message_label.text()

    view.show_issues(())
    assert not view.message_label.isVisible()


def test_import_and_export_summaries_are_shown(view) -> None:
    from types import SimpleNamespace

    view._on_imported(SimpleNamespace(imported=2, skipped=1))
    assert "2" in view.message_label.text()
    assert "1" in view.message_label.text()

    view._on_exported(SimpleNamespace(entries=4, path="sync_map.toml"))
    assert "4" in view.message_label.text()
    assert "sync_map.toml" in view.message_label.text()


def test_bind_controller_receives_signals(qtbot, fake_controller) -> None:
    widget = EntriesView(translator())
    qtbot.addWidget(widget)
    widget.bind_controller(fake_controller)

    fake_controller.entriesChanged.emit([make_entry(5)])
    assert widget.model.rowCount() == 1
    assert widget.model.entry_id_at(0) == 5
    fake_controller.busyChanged.emit(True)
    assert widget.busy.isVisibleTo(widget)


def test_constructible_without_controller(qtbot) -> None:
    widget = EntriesView(translator())
    qtbot.addWidget(widget)
    assert widget.controller is None
    assert widget.model.rowCount() == 0
    assert widget.export_button.isEnabled()  # inert, but present


def test_retranslate_keeps_widgets_and_translates_headers(qtbot, view) -> None:
    view.apply_rows([make_entry(1)])
    widgets = (view.add_button, view.import_button, view.export_button, view.delete_button)
    before = [button.text() for button in widgets]

    english = translator("en-US")
    view.retranslate(english)

    assert tuple(widgets) == (
        view.add_button,
        view.import_button,
        view.export_button,
        view.delete_button,
    )
    # Same widgets, new language: the pack supplies text instead of the inline fallback.
    assert [button.text() for button in widgets] != before
    assert [button.text() for button in widgets] == [
        english.tr("entries.action.add", "NEW ENTRY"),
        english.tr("entries.action.import", "IMPORT…"),
        english.tr("entries.action.export", "EXPORT…"),
        english.tr("entries.action.delete", "DELETE"),
    ]
    headers = [
        view.model.headerData(column, Qt.Orientation.Horizontal)
        for column in range(view.model.columnCount())
    ]
    assert all(headers) and all("entries.th." not in text for text in headers)
    assert view.empty_title.text() and view.empty_body.text()


def test_on_enter_refreshes(view, fake_controller) -> None:
    view.on_enter()
    assert fake_controller.calls_named("refresh")


# -- presentation: field-sheet surface --------------------------------------
def test_field_sheet_surface_survives_retranslate(qtbot, view) -> None:
    for name in (
        "entriesBody",
        "entriesToolbar",
        "entriesChips",
        "entriesChipAll",
        "entriesChipDraft",
        "entriesChipUploaded",
        "entriesChipFailed",
        "entriesChipDisabled",
        "entriesTableCard",
        "entriesTable",
        "entriesTableHeader",
        "entriesFootCount",
        "entriesLegend",
        "entriesNote",
        "entriesEmptyAction",
        "entriesEmptyImport",
    ):
        assert view.findChild(QWidget, name) is not None, name
    # Dense table, one delegate for the whole STATUS column, hard 1px grid.
    assert view.table.verticalHeader().defaultSectionSize() <= 30
    assert view.table.showGrid() is False
    assert isinstance(
        view.table.itemDelegateForColumn(int(Column.STATUS)), StatusPillDelegate
    )
    assert set(view.legend_labels) == set(EntryStatus)

    view.apply_rows([make_entry(1)])
    chips = tuple(view.chips.values())
    legend = tuple(view.legend_labels.values())
    foot = view.foot_count
    empty_action = view.empty_action

    english = translator("en-US")
    view.retranslate(english)

    assert tuple(view.chips.values()) == chips
    assert tuple(view.legend_labels.values()) == legend
    assert view.foot_count is foot
    assert view.empty_action is empty_action
    assert view.chips[None].text().startswith(
        english.tr("entries.filter.all", "ALL STATUSES")
    )
    assert view.legend_labels[EntryStatus.UPLOADED].text() == english.tr(
        "entries.filter.uploaded", "UPLOADED"
    )
    assert view.note_label.text()


def test_issue_banner_tracks_validation_issues(view) -> None:
    assert not view.issue_banner.isVisibleTo(view)

    view.show_issues((make_issue("KEY_EMPTY"),))
    assert view.issue_banner.isVisibleTo(view)
    assert view.issue_banner.property("tone") == "warning"
    assert view.message_label.isVisibleTo(view)
    assert view.message_label.text()

    view.show_issues(())
    assert not view.issue_banner.isVisibleTo(view)
    assert not view.message_label.isVisible()
    assert view.message_label.text() == ""


def test_status_chips_count_rows_and_drive_the_filter(qtbot, view, fake_controller) -> None:
    view.apply_rows(
        [
            make_entry(1),
            make_entry(2, "maps/b.bsp"),
            make_entry(3, "maps/c.bsp", status=EntryStatus.UPLOADED),
            make_entry(4, "maps/d.bsp", status=EntryStatus.FAILED),
            make_entry(5, "maps/e.bsp", status=EntryStatus.DISABLED),
        ]
    )
    assert view.chips[EntryStatus.DRAFT].text().endswith(" 2")
    assert view.chips[EntryStatus.UPLOADED].text().endswith(" 1")
    assert "5" in view.foot_count.text()
    assert "3" in view.foot_count.text()

    qtbot.mouseClick(
        view.chips[EntryStatus.FAILED], Qt.MouseButton.LeftButton
    )
    entry_filter = fake_controller.calls_named("refresh")[-1][1][0]
    assert isinstance(entry_filter, EntryFilter)
    assert entry_filter.status is EntryStatus.FAILED
    assert view.status_combo.currentIndex() == 3
    assert view.chips[EntryStatus.FAILED].isChecked()
