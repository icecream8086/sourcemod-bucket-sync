"""``EntryDialog``: one modal editor for a sync-map entry.

UI-LAYER section 9 (EntryDialog, 720 wide):

* fields ``key`` / ``dest`` / ``sync`` / read-only ``size`` + ``sha256``;
* the ``local_path`` row offers "choose local file..." and measures the file
  through ``EntriesController.probe_file`` (never on the GUI thread);
* saving is blocked while any ``Severity.ERROR`` issue exists, and every issue
  is rendered with :func:`ui.models.issues.issue_text` (locale key + inline
  English default, never a raw key name);
* the dialog is constructible with ``controller=None`` (pure render / layout
  tests) and only swaps text in :meth:`retranslate`.

View rules: no service call, no database access -- everything goes through the
controller's signals.
"""

from __future__ import annotations

from typing import Any, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ...domain.models import MapEntry, ValidationIssue
from ...domain.validation import validate_entry
from ..i18n.translator import Translator
from ..models.entries_model import format_size
from ..models.issues import EM_DASH, has_errors, issues_text

_FALLBACK_FILTER = "Source files (*.vpk *.bsp *.vmt *.vtf);;All files (*)"


def _basename(path: str) -> str:
    return str(path).replace("\\", "/").rsplit("/", 1)[-1]


class EntryDialog(QDialog):
    """Create (or edit) one entry: ``key`` / ``dest`` / ``sync`` + local file."""

    def __init__(
        self,
        translator: Translator,
        controller: Any | None = None,
        entry: MapEntry | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._translator = translator
        self._controller = controller
        self._entry = entry
        self._sha256: str | None = entry.sha256 if entry is not None else None
        self._size: int | None = entry.size if entry is not None else None
        self._local_path: str | None = entry.local_path if entry is not None else None
        self._pending_path: str | None = None
        self._probing = False
        self._saving = False
        self._issues: tuple[ValidationIssue, ...] = ()

        self.setObjectName("entryDialog")
        self.setModal(True)
        self.resize(720, 460)
        self._build_ui()
        self._populate()
        self._connect_controller()
        self.retranslate(translator)
        self._validate()

    # -- construction ------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 22, 26, 20)
        outer.setSpacing(14)

        self.title_label = QLabel(self)
        self.title_label.setObjectName("dialogTitle")
        outer.addWidget(self.title_label)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)

        self.key_label = QLabel(self)
        self.key_label.setObjectName("entryKeyLabel")
        self.key_edit = QLineEdit(self)
        self.key_edit.setObjectName("entryKey")
        form.addRow(self.key_label, self.key_edit)

        self.dest_label = QLabel(self)
        self.dest_label.setObjectName("entryDestLabel")
        dest_column = QWidget(self)
        dest_layout = QVBoxLayout(dest_column)
        dest_layout.setContentsMargins(0, 0, 0, 0)
        dest_layout.setSpacing(4)
        self.dest_edit = QLineEdit(dest_column)
        self.dest_edit.setObjectName("entryDest")
        self.dest_hint = QLabel(dest_column)
        self.dest_hint.setObjectName("entryDestHint")
        self.dest_hint.setWordWrap(True)
        self.dest_hint.setMinimumWidth(0)
        dest_layout.addWidget(self.dest_edit)
        dest_layout.addWidget(self.dest_hint)
        form.addRow(self.dest_label, dest_column)

        self.sync_label = QLabel(self)
        self.sync_label.setObjectName("entrySyncLabel")
        self.sync_check = QCheckBox(self)
        self.sync_check.setObjectName("entrySync")
        self.sync_check.setChecked(True if self._entry is None else bool(self._entry.sync))
        form.addRow(self.sync_label, self.sync_check)

        self.local_label = QLabel(self)
        self.local_label.setObjectName("entryLocalLabel")
        local_row = QWidget(self)
        local_layout = QHBoxLayout(local_row)
        local_layout.setContentsMargins(0, 0, 0, 0)
        local_layout.setSpacing(8)
        self.path_label = QLabel(local_row)
        self.path_label.setObjectName("entryPath")
        self.path_label.setMinimumWidth(0)
        self.choose_button = QPushButton(local_row)
        self.choose_button.setObjectName("entryChooseFile")
        local_layout.addWidget(self.path_label, 1)
        local_layout.addWidget(self.choose_button, 0)
        form.addRow(self.local_label, local_row)

        self.size_label = QLabel(self)
        self.size_label.setObjectName("entrySizeLabel")
        self.size_value = QLabel(self)
        self.size_value.setObjectName("entrySizeValue")
        form.addRow(self.size_label, self.size_value)

        self.sha_label = QLabel(self)
        self.sha_label.setObjectName("entryShaLabel")
        self.sha_value = QLabel(self)
        self.sha_value.setObjectName("entryShaValue")
        self.sha_value.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        form.addRow(self.sha_label, self.sha_value)

        outer.addLayout(form)

        self.error_label = QLabel(self)
        self.error_label.setObjectName("entryErrors")
        self.error_label.setWordWrap(True)
        self.error_label.setMinimumWidth(0)
        outer.addWidget(self.error_label)

        outer.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.cancel_button = QPushButton(self)
        self.cancel_button.setObjectName("entryCancel")
        self.save_button = QPushButton(self)
        self.save_button.setObjectName("entrySave")
        self.save_button.setDefault(True)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.save_button)
        outer.addLayout(buttons)

        # Intent only: local validation + controller calls.
        self.key_edit.textChanged.connect(self._validate)
        self.dest_edit.textChanged.connect(self._validate)
        self.sync_check.toggled.connect(self._validate)
        self.choose_button.clicked.connect(self._on_choose_file)
        self.save_button.clicked.connect(self._on_save)
        self.cancel_button.clicked.connect(self.reject)

    def _populate(self) -> None:
        if self._entry is not None:
            self.key_edit.setText(self._entry.key)
            self.dest_edit.setText(self._entry.dest or "")
            self._render_local_file()
            self._render_measurement()

    def _connect_controller(self) -> None:
        if self._controller is None:
            return
        probed = getattr(self._controller, "probed", None)
        if probed is not None:
            probed.connect(self._on_probed)
        saved = getattr(self._controller, "entrySaved", None)
        if saved is not None:
            saved.connect(self._on_entry_saved)
        errors = getattr(self._controller, "errorOccurred", None)
        if errors is not None:
            errors.connect(self._on_error)

    # -- validation --------------------------------------------------------
    def validation_issues(self) -> tuple[ValidationIssue, ...]:
        return self._issues

    def _validate(self, *_args: object) -> tuple[ValidationIssue, ...]:
        """Pure domain validation of the current fields (no I/O)."""
        dest = self.dest_edit.text().strip() or None
        self._issues = validate_entry(
            self.key_edit.text(), dest, self.sync_check.isChecked(), self._sha256
        )
        self._render_issues()
        self._refresh_save_enabled()
        return self._issues

    def _refresh_save_enabled(self) -> None:
        can_save = not self._probing and not self._saving
        if can_save and has_errors(self._issues):
            can_save = False
        self.save_button.setEnabled(can_save)

    def _render_issues(self) -> None:
        if not self._issues:
            self.error_label.setText("")
            self.error_label.setVisible(False)
            return
        self.error_label.setText(issues_text(self._translator, self._issues))
        self.error_label.setVisible(True)

    def _render_issue_list(self, issues: Sequence[ValidationIssue]) -> None:
        self._issues = tuple(issues)
        if not self._issues:
            self.error_label.setText("")
            self.error_label.setVisible(False)
        else:
            self.error_label.setText(issues_text(self._translator, self._issues))
            self.error_label.setVisible(True)
        self._refresh_save_enabled()

    # -- local file --------------------------------------------------------
    def _render_local_file(self) -> None:
        if self._local_path:
            self.path_label.setText(_basename(self._local_path))
            self.path_label.setToolTip(str(self._local_path))
        else:
            self.path_label.setText(
                self._translator.tr("entry.local.unbound", "not bound")
            )
            self.path_label.setToolTip(
                self._translator.tr(
                    "entry.local.unbound.tip",
                    "Imported entries have no local file until you pick one.",
                )
            )

    def _render_measurement(self) -> None:
        self.size_value.setText(format_size(self._size))
        self.sha_value.setText(self._sha256 or EM_DASH)

    def _on_choose_file(self) -> None:
        selected, _selected_filter = QFileDialog.getOpenFileName(
            self,
            self._translator.tr("entry.file.dialog_title", "Choose the local file"),
            "",
            self._translator.tr("entry.file.filter", _FALLBACK_FILTER),
        )
        if not selected:
            return
        self._pending_path = str(selected)
        if self._controller is None:
            self._local_path = self._pending_path
            self._pending_path = None
            self._render_local_file()
            return
        self._probing = True
        self._refresh_save_enabled()
        self._controller.probe_file(self._pending_path)

    def _on_probed(self, probe: object) -> None:
        if self._pending_path is None:
            return
        self._local_path = self._pending_path
        self._pending_path = None
        size = getattr(probe, "size", None)
        sha256 = getattr(probe, "sha256", None)
        if size is not None:
            self._size = int(size)
        if sha256 is not None:
            self._sha256 = str(sha256)
        self._probing = False
        self._render_local_file()
        self._render_measurement()
        self._validate()

    # -- submit ------------------------------------------------------------
    def _on_save(self) -> None:
        issues = self._validate()
        if has_errors(issues):
            return
        key = self.key_edit.text().strip()
        dest_text = self.dest_edit.text().strip()
        dest = dest_text or None
        sync = self.sync_check.isChecked()
        if self._controller is None:
            self.accept()
            return
        self._saving = True
        self._refresh_save_enabled()
        if self._entry is not None and self._entry.id is not None:
            self._controller.update_entry(
                int(self._entry.id),
                key=key,
                dest=dest_text,
                sync=sync,
                sha256=self._sha256,
                expected_revision=int(self._entry.revision),
            )
        else:
            self._controller.create_entry(
                key,
                dest,
                sync,
                self._local_path,
                sha256=self._sha256,
                size=self._size,
            )

    def _on_entry_saved(self, _entry: object) -> None:
        if self._saving:
            self._saving = False
            self.accept()

    def _on_error(self, issues: object) -> None:
        if not self._saving:
            return
        self._saving = False
        self._probing = False
        self._render_issue_list(tuple(issues or ()))  # type: ignore[arg-type]
        self._refresh_save_enabled()

    # -- i18n --------------------------------------------------------------
    def retranslate(self, translator: Translator) -> None:
        """Swap every visible string; never rebuild a widget."""
        self._translator = translator
        self.setWindowTitle(
            translator.tr("entry.dialog.title", "ENTRY")
            if self._entry is None
            else translator.tr("entry.dialog.edit_title", "EDIT ENTRY")
        )
        self.title_label.setText(self.windowTitle())
        self.key_label.setText(translator.tr("entry.field.key", "key"))
        self.dest_label.setText(translator.tr("entry.field.dest", "dest"))
        self.sync_label.setText(translator.tr("entry.field.sync", "sync"))
        self.local_label.setText(translator.tr("entry.field.local", "local file"))
        self.size_label.setText(translator.tr("entry.field.size", "size"))
        self.sha_label.setText(translator.tr("entry.field.sha256", "sha256"))
        self.key_edit.setPlaceholderText(
            translator.tr("entry.field.key.placeholder", "maps/example.bsp")
        )
        self.dest_edit.setPlaceholderText(
            translator.tr(
                "entry.field.dest.placeholder", "left4dead2/addons/… (blank = default)"
            )
        )
        self.dest_hint.setText(
            translator.tr(
                "entry.field.dest.hint",
                "Leave blank to derive the destination from the key.",
            )
        )
        self.choose_button.setText(
            translator.tr("entry.local.choose", "Choose local file…")
        )
        self.save_button.setText(translator.tr("common.save", "SAVE"))
        self.cancel_button.setText(translator.tr("common.cancel", "CANCEL"))
        self.key_edit.setAccessibleName(self.key_label.text())
        self.dest_edit.setAccessibleName(self.dest_label.text())
        self.sync_check.setAccessibleName(self.sync_label.text())
        self._render_local_file()
        self._render_measurement()
        self._render_issues()


__all__ = ["EntryDialog"]
