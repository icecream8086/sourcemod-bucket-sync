"""``ImportDialog``: pick a ``sync_map.toml`` and show the import report.

Flow (UI-LAYER section 9, M1): choose the file -> ``EntriesController.import_map``
-> the controller emits ``imported(ImportReport)``; this dialog only renders the
summary (imported / skipped / issue codes) and never applies anything itself.
A syntax error keeps the catalog untouched (all-or-nothing is in
``ImportService``) and is shown with its line/column params.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..i18n.translator import Translator
from ..models.issues import issue_text

_FALLBACK_FILTER = "sync_map.toml (*.toml);;All files (*)"


class ImportDialog(QDialog):
    """Choose one sync map and render the resulting ``ImportReport``."""

    def __init__(
        self,
        translator: Translator,
        controller: Any | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._translator = translator
        self._controller = controller
        self._report: object | None = None
        self._importing = False

        self.setObjectName("importDialog")
        self.setModal(True)
        self.resize(720, 420)
        self._build_ui()
        self._connect_controller()
        self.retranslate(translator)
        self._refresh_enabled()

    # -- construction ------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 22, 26, 20)
        outer.setSpacing(12)

        self.title_label = QLabel(self)
        self.title_label.setObjectName("dialogTitle")
        outer.addWidget(self.title_label)

        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("importHint")
        self.hint_label.setWordWrap(True)
        self.hint_label.setMinimumWidth(0)
        outer.addWidget(self.hint_label)

        path_row = QHBoxLayout()
        path_row.setSpacing(8)
        self.path_edit = QLineEdit(self)
        self.path_edit.setObjectName("importPath")
        self.browse_button = QPushButton(self)
        self.browse_button.setObjectName("importBrowse")
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(self.browse_button, 0)
        outer.addLayout(path_row)

        self.summary_label = QLabel(self)
        self.summary_label.setObjectName("importSummary")
        self.summary_label.setWordWrap(True)
        self.summary_label.setMinimumWidth(0)
        outer.addWidget(self.summary_label)

        self.issues_view = QPlainTextEdit(self)
        self.issues_view.setObjectName("importIssues")
        self.issues_view.setReadOnly(True)
        self.issues_view.setMaximumHeight(200)
        self.issues_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        outer.addWidget(self.issues_view, 1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.import_button = QPushButton(self)
        self.import_button.setObjectName("importRun")
        self.import_button.setDefault(True)
        self.close_button = QPushButton(self)
        self.close_button.setObjectName("importClose")
        buttons.addWidget(self.close_button)
        buttons.addWidget(self.import_button)
        outer.addLayout(buttons)

        self.path_edit.textChanged.connect(self._refresh_enabled)
        self.browse_button.clicked.connect(self._on_browse)
        self.import_button.clicked.connect(self._on_import)
        self.close_button.clicked.connect(self.reject)

    def _connect_controller(self) -> None:
        if self._controller is None:
            return
        imported = getattr(self._controller, "imported", None)
        if imported is not None:
            imported.connect(self._on_imported)
        errors = getattr(self._controller, "errorOccurred", None)
        if errors is not None:
            errors.connect(self._on_error)

    # -- state -------------------------------------------------------------
    def path(self) -> str:
        return self.path_edit.text().strip()

    def report(self) -> object | None:
        return self._report

    def _refresh_enabled(self) -> None:
        self.import_button.setEnabled(bool(self.path()) and not self._importing)

    # -- actions -----------------------------------------------------------
    def _on_browse(self) -> None:
        selected, _selected_filter = QFileDialog.getOpenFileName(
            self,
            self._translator.tr("import.file.dialog_title", "Choose sync_map.toml"),
            "",
            self._translator.tr("import.file.filter", _FALLBACK_FILTER),
        )
        if selected:
            self.path_edit.setText(str(selected))

    def _on_import(self) -> None:
        path = self.path()
        if not path or self._importing or self._controller is None:
            self._refresh_enabled()
            return
        self._importing = True
        self._refresh_enabled()
        self._controller.import_map(path)

    def _on_imported(self, report: object) -> None:
        self._report = report
        self._importing = False
        self.summary_label.setText(self.report_text(report))
        self.issues_view.setPlainText(self.issue_lines(report))
        self._refresh_enabled()

    def _on_error(self, issues: object) -> None:
        self._importing = False
        rendered = " · ".join(
            issue_text(self._translator, issue) for issue in (issues or ())  # type: ignore[union-attr]
        )
        self.summary_label.setText(rendered)
        self._refresh_enabled()

    # -- rendering ---------------------------------------------------------
    def report_text(self, report: object) -> str:
        """One-line summary of an ``ImportReport`` (public: unit-testable)."""
        imported = int(getattr(report, "imported", 0) or 0)
        skipped = int(getattr(report, "skipped", 0) or 0)
        path = str(getattr(report, "path", "") or "")
        summary = self._translator.tr(
            "import.report.summary",
            "Imported {imported}, skipped {skipped}.",
            imported=imported,
            skipped=skipped,
        )
        if path:
            summary = f"{summary} {path}"
        if bool(getattr(report, "aborted", False)):
            summary = (
                self._translator.tr(
                    "import.report.aborted",
                    "Nothing applied: fix the syntax error and try again.",
                )
                + " "
                + summary
            )
        errors = tuple(getattr(report, "errors", ()) or ())
        if errors:
            summary = f"{summary} {issue_text(self._translator, errors[0])}"
        return summary

    def issue_lines(self, report: object) -> str:
        """One line per issue (code + translated sentence), capped at 50."""
        lines: list[str] = []
        for issue in tuple(getattr(report, "issues", ()) or ())[:50]:
            code = str(getattr(issue, "code", ""))
            text = issue_text(self._translator, issue)
            lines.append(f"{code}: {text}" if code else text)
        return "\n".join(lines)

    # -- i18n --------------------------------------------------------------
    def retranslate(self, translator: Translator) -> None:
        self._translator = translator
        self.setWindowTitle(translator.tr("import.dialog.title", "IMPORT SYNC MAP"))
        self.title_label.setText(self.windowTitle())
        self.hint_label.setText(
            translator.tr(
                "import.dialog.hint",
                "Importing only creates local drafts: nothing is uploaded and "
                "the bucket is never touched.",
            )
        )
        self.path_edit.setPlaceholderText(
            translator.tr("import.field.path", "path to sync_map.toml")
        )
        self.browse_button.setText(translator.tr("common.browse", "BROWSE…"))
        self.import_button.setText(translator.tr("import.action.run", "IMPORT"))
        self.close_button.setText(translator.tr("common.close", "CLOSE"))
        self.issues_view.setAccessibleName(
            translator.tr("import.report.issues", "IMPORT ISSUES")
        )
        if self._report is not None:
            self.summary_label.setText(self.report_text(self._report))
            self.issues_view.setPlainText(self.issue_lines(self._report))


__all__ = ["ImportDialog"]
