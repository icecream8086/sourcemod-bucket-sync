"""Dialogs: ``EntryDialog`` (validation + probe + save), ``ImportDialog``,
``ProfileDialog``.

The dialogs are exercised through their widgets (``click()``, ``setText``) and
their controller signals -- never through ``exec()``, so nothing blocks in CI and
no test needs a timer.  A stub ``QFileDialog`` keeps the native picker out of the
loop.
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QDialog

from bucket_publisher.application.entry_service import FileProbe
from bucket_publisher.application.import_service import ImportReport
from bucket_publisher.domain.models import BucketProfile
from bucket_publisher.domain.validation import make_issue
from bucket_publisher.ui.dialogs import entry_dialog as entry_dialog_module
from bucket_publisher.ui.dialogs.entry_dialog import EntryDialog
from bucket_publisher.ui.dialogs.import_dialog import ImportDialog
from bucket_publisher.ui.dialogs.profile_dialog import ProfileDialog
from ui_fakes import (
    FakeEntriesController,
    FakeSourcesController,
    make_entry,
    translator,
)


@pytest.fixture
def tr():
    return translator()


class StubFileDialog:
    """Stand-in for ``QFileDialog`` (module-level monkeypatch target)."""

    open_result: tuple[str, str] = ("", "")
    save_result: tuple[str, str] = ("", "")

    @staticmethod
    def getOpenFileName(*_args: object, **_kwargs: object) -> tuple[str, str]:
        return StubFileDialog.open_result

    @staticmethod
    def getSaveFileName(*_args: object, **_kwargs: object) -> tuple[str, str]:
        return StubFileDialog.save_result


# --------------------------------------------------------------------------- #
# EntryDialog
# --------------------------------------------------------------------------- #
def test_entry_dialog_blocks_save_without_a_key(qtbot, tr) -> None:
    dialog = EntryDialog(tr)
    qtbot.addWidget(dialog)
    dialog.show()

    assert not dialog.save_button.isEnabled()
    dialog.key_edit.setText("maps/a.bsp")
    assert dialog.save_button.isEnabled()
    dialog.key_edit.setText("")
    assert not dialog.save_button.isEnabled()


def test_entry_dialog_blocks_invalid_dest_and_explains(qtbot, tr) -> None:
    dialog = EntryDialog(tr)
    qtbot.addWidget(dialog)
    dialog.key_edit.setText("maps/a.bsp")
    dialog.dest_edit.setText("C:/absolute/a.bsp")

    assert not dialog.save_button.isEnabled()
    codes = [issue.code for issue in dialog.validation_issues()]
    assert "DEST_DRIVE" in codes
    assert dialog.error_label.isVisibleTo(dialog)
    assert dialog.error_label.text()
    assert "DEST_DRIVE" not in dialog.error_label.text()  # translated, not a code


def test_entry_dialog_save_forwards_to_controller(qtbot, tr) -> None:
    controller = FakeEntriesController()
    dialog = EntryDialog(tr, controller)
    qtbot.addWidget(dialog)
    dialog.key_edit.setText("maps/a.bsp")
    dialog.dest_edit.setText("left4dead2/custom/a.bsp")
    dialog.sync_check.setChecked(False)

    dialog.save_button.click()

    calls = controller.calls_named("create_entry")
    assert len(calls) == 1
    _, args, kwargs = calls[0]
    assert args[0] == "maps/a.bsp"
    assert args[1] == "left4dead2/custom/a.bsp"
    assert args[2] is False
    assert args[3] is None
    assert kwargs["sha256"] is None
    assert kwargs["size"] is None
    assert not dialog.save_button.isEnabled()  # in flight
    assert controller.calls_named("update_entry") == []


def test_entry_dialog_closes_after_entry_saved(qtbot, tr) -> None:
    controller = FakeEntriesController()
    dialog = EntryDialog(tr, controller)
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.key_edit.setText("maps/a.bsp")
    dialog.save_button.click()

    controller.entrySaved.emit(make_entry(7))
    assert dialog.result() == int(QDialog.DialogCode.Accepted)


def test_entry_dialog_shows_controller_issues_inline(qtbot, tr) -> None:
    controller = FakeEntriesController()
    dialog = EntryDialog(tr, controller)
    qtbot.addWidget(dialog)
    dialog.key_edit.setText("maps/a.bsp")
    dialog.save_button.click()

    controller.errorOccurred.emit((make_issue("KEY_TOO_LONG", params={"bytes": 2000, "limit": 1024}),))

    assert dialog.error_label.isVisibleTo(dialog)
    assert "2000" in dialog.error_label.text()
    assert not dialog.save_button.isEnabled()

    # Retrying and failing only with a warning leaves the dialog usable again.
    dialog.key_edit.setText("maps/b.bsp")  # re-validates and re-enables save
    assert dialog.save_button.isEnabled()
    dialog.save_button.click()
    controller.errorOccurred.emit((make_issue("KEY_NOT_NFC"),))
    assert dialog.save_button.isEnabled()
    assert dialog.error_label.text()


def test_entry_dialog_probe_flow(qtbot, tr, monkeypatch, tmp_path) -> None:
    controller = FakeEntriesController()
    dialog = EntryDialog(tr, controller)
    qtbot.addWidget(dialog)
    dialog.key_edit.setText("addons/addon.vpk")

    target = tmp_path / "addon.vpk"
    target.write_bytes(b"vpk")
    monkeypatch.setattr(entry_dialog_module, "QFileDialog", StubFileDialog)
    StubFileDialog.open_result = (str(target), "")

    dialog.choose_button.click()
    calls = controller.calls_named("probe_file")
    assert calls == [("probe_file", (str(target),), {})]
    assert not dialog.save_button.isEnabled()  # probing blocks save

    dialog._on_probed(FileProbe(size=42, sha256="b" * 64))
    assert dialog.save_button.isEnabled()
    assert "42" in dialog.size_value.text()
    assert dialog.sha_value.text() == "b" * 64

    dialog.save_button.click()
    _, args, kwargs = controller.calls_named("create_entry")[0]
    assert args[3] == str(target)
    assert kwargs["size"] == 42
    assert kwargs["sha256"] == "b" * 64


def test_entry_dialog_edit_existing_entry_uses_update(qtbot, tr) -> None:
    controller = FakeEntriesController()
    row = make_entry(9, "maps/old.bsp", revision=3)
    dialog = EntryDialog(tr, controller, entry=row)
    qtbot.addWidget(dialog)

    assert dialog.key_edit.text() == "maps/old.bsp"
    dialog.key_edit.setText("maps/new.bsp")
    dialog.save_button.click()

    calls = controller.calls_named("update_entry")
    assert len(calls) == 1
    _, args, kwargs = calls[0]
    assert args[0] == 9
    assert kwargs["key"] == "maps/new.bsp"
    assert kwargs["expected_revision"] == 3


def test_entry_dialog_retranslate_keeps_widgets(qtbot, tr) -> None:
    dialog = EntryDialog(tr)
    qtbot.addWidget(dialog)
    widgets = (
        dialog.key_edit,
        dialog.dest_edit,
        dialog.sync_check,
        dialog.choose_button,
        dialog.save_button,
        dialog.cancel_button,
    )
    texts = [button.text() for button in (dialog.save_button, dialog.cancel_button)]

    english = translator("en-US")
    dialog.retranslate(english)

    assert widgets == (
        dialog.key_edit,
        dialog.dest_edit,
        dialog.sync_check,
        dialog.choose_button,
        dialog.save_button,
        dialog.cancel_button,
    )
    assert texts != [dialog.save_button.text(), dialog.cancel_button.text()]
    assert [dialog.save_button.text(), dialog.cancel_button.text()] == [
        english.tr("common.save", "SAVE"),
        english.tr("common.cancel", "CANCEL"),
    ]
    assert dialog.save_button.text() and dialog.cancel_button.text()
    assert not dialog.save_button.isEnabled()


# --------------------------------------------------------------------------- #
# ImportDialog
# --------------------------------------------------------------------------- #
def test_import_dialog_requires_a_path(qtbot, tr) -> None:
    dialog = ImportDialog(tr, FakeEntriesController())
    qtbot.addWidget(dialog)
    assert not dialog.import_button.isEnabled()
    dialog.path_edit.setText("sync_map.toml")
    assert dialog.import_button.isEnabled()


def test_import_dialog_calls_controller_once(qtbot, tr) -> None:
    controller = FakeEntriesController()
    dialog = ImportDialog(tr, controller)
    qtbot.addWidget(dialog)
    dialog.path_edit.setText("sync_map.toml")

    dialog.import_button.click()
    dialog.import_button.click()  # ignored while the import is in flight

    assert controller.calls_named("import_map") == [
        ("import_map", ("sync_map.toml",), {})
    ]
    assert not dialog.import_button.isEnabled()


def test_import_dialog_renders_the_report(qtbot, tr) -> None:
    controller = FakeEntriesController()
    dialog = ImportDialog(tr, controller)
    qtbot.addWidget(dialog)
    dialog.path_edit.setText("sync_map.toml")
    dialog.import_button.click()

    report = ImportReport(
        imported=2,
        skipped=1,
        issues=(make_issue("IMPORT_ENTRY_SKIPPED", params={"index": 1, "code": "KEY_EMPTY"}),),
        path="sync_map.toml",
    )
    controller.imported.emit(report)

    assert "2" in dialog.summary_label.text()
    assert "1" in dialog.summary_label.text()
    assert "IMPORT_ENTRY_SKIPPED" in dialog.issues_view.toPlainText()
    assert dialog.import_button.isEnabled()  # a second import is allowed


def test_import_dialog_syntax_error_is_reported(qtbot, tr) -> None:
    dialog = ImportDialog(tr, FakeEntriesController())
    qtbot.addWidget(dialog)
    report = ImportReport(
        imported=0,
        skipped=0,
        issues=(make_issue("IMPORT_SYNTAX_ERROR", params={"line": 3, "column": 7}),),
    )
    dialog._on_imported(report)
    text = dialog.summary_label.text()
    assert "3" in text and "7" in text
    assert "IMPORT_SYNTAX_ERROR" in dialog.issues_view.toPlainText()


def test_import_dialog_surfaces_controller_errors(qtbot, tr) -> None:
    controller = FakeEntriesController()
    dialog = ImportDialog(tr, controller)
    qtbot.addWidget(dialog)
    dialog.path_edit.setText("sync_map.toml")
    dialog.import_button.click()

    controller.errorOccurred.emit((make_issue("PROFILE_REQUIRED"),))
    assert dialog.summary_label.text()
    assert dialog.import_button.isEnabled()


# --------------------------------------------------------------------------- #
# ProfileDialog
# --------------------------------------------------------------------------- #
def test_profile_dialog_create_forwards_identity(qtbot, tr) -> None:
    controller = FakeSourcesController()
    dialog = ProfileDialog(tr, controller)
    qtbot.addWidget(dialog)
    dialog.name_edit.setText("main")
    dialog.endpoint_edit.setText("http://127.0.0.1:9000")
    dialog.bucket_edit.setText("addons")
    dialog.region_edit.setText("us-east-1")

    dialog.save_button.click()

    calls = controller.calls_named("create_profile")
    assert len(calls) == 1
    _, args, kwargs = calls[0]
    assert args[:4] == ("main", "http://127.0.0.1:9000", "addons", "us-east-1")
    assert kwargs["path_style"] is True
    assert not dialog.save_button.isEnabled()


def test_profile_dialog_closes_after_save(qtbot, tr) -> None:
    controller = FakeSourcesController()
    dialog = ProfileDialog(tr, controller)
    qtbot.addWidget(dialog)
    dialog.save_button.click()

    controller.profileSaved.emit(
        BucketProfile(
            name="main",
            endpoint="http://127.0.0.1:9000",
            region="us-east-1",
            bucket="addons",
            id=1,
        )
    )
    assert dialog.result() == int(QDialog.DialogCode.Accepted)


def test_profile_dialog_shows_validation_issues(qtbot, tr) -> None:
    controller = FakeSourcesController()
    dialog = ProfileDialog(tr, controller)
    qtbot.addWidget(dialog)
    dialog.save_button.click()

    controller.errorOccurred.emit((make_issue("PROFILE_NAME_INVALID"),))
    assert dialog.error_label.isVisibleTo(dialog)
    assert dialog.error_label.text()
    assert dialog.save_button.isEnabled()


def test_profile_dialog_edit_uses_update(qtbot, tr) -> None:
    controller = FakeSourcesController()
    profile = BucketProfile(
        name="old",
        endpoint="http://127.0.0.1:9000",
        region="us-east-1",
        bucket="addons",
        id=4,
    )
    dialog = ProfileDialog(tr, controller, profile=profile)
    qtbot.addWidget(dialog)
    assert dialog.name_edit.text() == "old"
    dialog.name_edit.setText("renamed")
    dialog.save_button.click()

    calls = controller.calls_named("update_profile")
    assert len(calls) == 1
    _, args, kwargs = calls[0]
    assert args[0] == 4
    assert kwargs["name"] == "renamed"
    assert kwargs["bucket"] == "addons"


def test_profile_dialog_constructible_without_controller(qtbot, tr) -> None:
    dialog = ProfileDialog(tr)
    qtbot.addWidget(dialog)
    assert dialog.name_edit.text() == ""
    assert dialog.path_style_check.isChecked()
    dialog.save_button.click()
    assert dialog.result() == int(QDialog.DialogCode.Accepted)
