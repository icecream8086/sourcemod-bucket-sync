"""``EntriesView``: the sync-map ledger page (UI-LAYER sections 2/3/9).

The page is a real M1 view rendered as a field-operations sheet: a compact
toolbar, status-count chips, a hard-ruled issue banner, the dense
:class:`EntriesTableModel` in a ``QTableView``, a footer count + legend, an
empty-state card and a busy indicator.  It renders only:

* data arrives through ``EntriesController.entriesChanged(list[MapEntry])``;
* the search/filter/buttons forward intent to the controller;
* dialogs (:class:`EntryDialog`, :class:`ImportDialog`) are opened here but do
  their own controller calls;
* ``retranslate`` swaps text in place -- widgets are never rebuilt, so the
  selection, focus and scroll position survive a language switch.

Presentation only: the controller API is untouched and every cell is painted
from model roles (the STATUS column uses :class:`StatusPillDelegate`, one
delegate for the whole column -- no per-row widgets).
"""

from __future__ import annotations

from typing import Sequence

from PySide6.QtCore import QModelIndex, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QKeySequence,
    QPainter,
    QPalette,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ...domain.models import EntryStatus, MapEntry, ValidationIssue
from ..controllers.entries_controller import EntriesController, EntryFilter
from ..dialogs.entry_dialog import EntryDialog
from ..dialogs.import_dialog import ImportDialog
from ..i18n.translator import Translator
from ..models.entries_model import Column, EntriesTableModel, EntryIdRole, StatusRole
from ..models.issues import issues_text
from ..theme.tokens import THEMES
from ..components import Banner, repolish as _repolish
from .base import PageBase

_STATUS_ORDER: tuple[EntryStatus, ...] = (
    EntryStatus.DRAFT,
    EntryStatus.UPLOADED,
    EntryStatus.FAILED,
    EntryStatus.DISABLED,
)
_STATUS_DEFAULTS = {
    EntryStatus.DRAFT: "DRAFT",
    EntryStatus.UPLOADED: "UPLOADED",
    EntryStatus.FAILED: "FAILED",
    EntryStatus.DISABLED: "DISABLED",
}

#: Lime/signal are theme-invariant in ``theme/tokens.py``; the delegate needs a
#: concrete colour for the status tag.  Everything else comes from ``QPalette``
#: so a theme switch repaints correctly without rebuilding the view.
_LIME = QColor(THEMES["default"].lime)
_SIGNAL = QColor(THEMES["default"].signal)




class StatusPillDelegate(QStyledItemDelegate):
    """Paint ``STATUS`` as a hard-edged tag; one delegate serves every row."""

    _FILLED = ("uploaded", "failed")

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        font = QFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        font.setPixelSize(10)
        font.setBold(True)
        self._font = font

    def paint(  # noqa: D102 - Qt override
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget is not None else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        status = index.data(StatusRole)
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        key = getattr(status, "value", status)
        if key not in ("draft", "uploaded", "failed", "disabled") or not text:
            return

        palette = opt.palette
        ink = palette.color(QPalette.ColorRole.Text)
        paper = palette.color(QPalette.ColorRole.Base)
        rect = opt.rect.adjusted(5, 5, -7, -5)
        if rect.width() <= 0 or rect.height() <= 0:
            return

        if key == "uploaded":
            fill, border = _LIME, ink
            text_color = QColor(Qt.GlobalColor.black)
        elif key == "failed":
            fill, border = _SIGNAL, _SIGNAL
            text_color = QColor(Qt.GlobalColor.black)
        elif key == "disabled":
            fill = palette.color(QPalette.ColorRole.AlternateBase)
            border = palette.color(QPalette.ColorRole.PlaceholderText)
            text_color = border
        else:
            fill, border, text_color = paper, ink, ink

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(rect, fill)
        pen = painter.pen()
        pen.setColor(border)
        pen.setWidth(1)
        pen.setStyle(
            Qt.PenStyle.DashLine if key == "disabled" else Qt.PenStyle.SolidLine
        )
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(rect.adjusted(0, 0, -1, -1))
        painter.setFont(self._font)
        painter.setPen(text_color)
        painter.drawText(
            rect.adjusted(6, 0, -4, 0),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            text.upper(),
        )
        painter.restore()


class EntriesView(PageBase):
    """The Entries page: toolbar + chips + ledger table + empty/busy states."""

    page_id = "entries"
    page_index = 1
    title_key = "page.entries.title"
    title_default = "ENTRIES"
    subtitle_key = "page.entries.subtitle"
    subtitle_default = "The sync map as a ledger: key, dest, sha256, sync."

    def __init__(
        self,
        translator: Translator,
        controller: EntriesController | None = None,
        parent: QWidget | None = None,
    ) -> None:
        # The model/body exist before ``PageBase.__init__`` calls the overridden
        # ``build_body`` and ``retranslate`` hook.
        self._controller: EntriesController | None = None
        self._model = EntriesTableModel(translator, controller=None)
        self._last_issues: tuple[ValidationIssue, ...] = ()
        self._busy = False
        self.chips: dict[EntryStatus | None, QPushButton] = {}
        self.legend_labels: dict[EntryStatus, QLabel] = {}
        super().__init__(translator, parent)
        self._model.setParent(self)
        layout = self._content.layout()
        if layout is not None:
            layout.setStretchFactor(self._body, 1)
        if controller is not None:
            self.bind_controller(controller)

    # -- page construction -------------------------------------------------
    def build_body(self, parent: QWidget) -> QWidget:  # noqa: D401
        """The real page body (overrides the page body card)."""
        body = QFrame(parent)
        self._body = body
        body.setObjectName("entriesBody")
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        body.setMinimumSize(0, 0)
        body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        outer = QVBoxLayout(body)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        outer.addWidget(self._build_toolbar(body))
        outer.addWidget(self._build_busy(body))
        outer.addWidget(self._build_issue_banner(body))
        outer.addWidget(self._build_table_card(body), 1)
        outer.addWidget(self._build_empty_card(body))
        outer.addWidget(self._build_note(body))
        self._wire_body()
        self._update_empty_state()
        return body

    def _build_toolbar(self, parent: QWidget) -> QWidget:
        toolbar = QFrame(parent)
        toolbar.setObjectName("entriesToolbar")
        layout = QVBoxLayout(toolbar)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(8)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.add_button = QPushButton(toolbar)
        self.add_button.setObjectName("entriesAddButton")
        self.import_button = QPushButton(toolbar)
        self.import_button.setObjectName("entriesImportButton")
        self.export_button = QPushButton(toolbar)
        self.export_button.setObjectName("entriesExportButton")
        self.delete_button = QPushButton(toolbar)
        self.delete_button.setObjectName("entriesDeleteButton")
        self.delete_button.setEnabled(False)
        for button in (
            self.add_button,
            self.import_button,
            self.export_button,
            self.delete_button,
        ):
            actions.addWidget(button)
        actions.addStretch(1)

        self.search_edit = QLineEdit(toolbar)
        self.search_edit.setObjectName("entrySearch")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(200)
        self.search_edit.setMaximumWidth(320)
        actions.addWidget(self.search_edit, 0)

        # The visible status filter is the chip strip; the combo stays as the
        # single source of filter state (tests and programmatic callers use it).
        self.status_combo = QComboBox(toolbar)
        self.status_combo.setObjectName("entryStatusFilter")
        self.status_combo.addItem("", None)
        for status in _STATUS_ORDER:
            self.status_combo.addItem("", status)
        self.status_combo.setVisible(False)
        actions.addWidget(self.status_combo, 0)

        layout.addLayout(actions)
        layout.addLayout(self._build_chip_row(toolbar))
        return toolbar

    def _build_chip_row(self, parent: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        chips = QFrame(parent)
        chips.setObjectName("entriesChips")
        chips_layout = QHBoxLayout(chips)
        chips_layout.setContentsMargins(0, 0, 0, 0)
        chips_layout.setSpacing(4)

        self._chip_group = QButtonGroup(self)
        self._chip_group.setExclusive(True)
        specs: tuple[tuple[EntryStatus | None, str], ...] = (
            (None, "entriesChipAll"),
            *((status, f"entriesChip{status.name.title()}") for status in _STATUS_ORDER),
        )
        for status, name in specs:
            chip = QPushButton(chips)
            chip.setObjectName(name)
            chip.setProperty("chip", True)
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(
                lambda _checked=False, value=status: self._on_chip_clicked(value)
            )
            self._chip_group.addButton(chip)
            chips_layout.addWidget(chip)
            self.chips[status] = chip
        self.chips[None].setChecked(True)

        row.addWidget(chips, 0)
        row.addStretch(1)
        return row

    def _build_busy(self, parent: QWidget) -> QWidget:
        self.busy = QProgressBar(parent)
        self.busy.setObjectName("entriesBusy")
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setFixedHeight(3)
        self.busy.setVisible(False)
        return self.busy

    def _build_issue_banner(self, parent: QWidget) -> QWidget:
        # Reuse the shared Banner (tone repainted per message) but keep
        # ``message_label`` as the text label for API/test compatibility.
        self.issue_banner = Banner(self._translator, tone="warning", parent=parent)
        self.issue_banner.setVisible(False)
        self.message_label = self.issue_banner.text_label
        self.message_label.setObjectName("entriesMessage")
        return self.issue_banner

    def _build_table_card(self, parent: QWidget) -> QWidget:
        card = QFrame(parent)
        card.setObjectName("entriesTableCard")
        self.table_card = card
        layout = QVBoxLayout(card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.table = QTableView(card)
        self.table.setObjectName("entriesTable")
        self.table.setModel(self._model)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setSortingEnabled(False)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.table.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel
        )
        self.table.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
        )
        self.table.setMinimumHeight(240)
        self.table.setMinimumWidth(0)
        self.table.setMouseTracking(True)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(28)
        self.table.verticalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Fixed
        )
        self.table.setItemDelegateForColumn(
            int(Column.STATUS), StatusPillDelegate(self.table)
        )

        header = self.table.horizontalHeader()
        header.setObjectName("entriesTableHeader")
        header.setFixedHeight(30)
        header.setHighlightSections(False)
        header.setSectionsMovable(False)
        header.setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(
            int(Column.KEY), QHeaderView.ResizeMode.Stretch
        )
        header.setSectionResizeMode(
            int(Column.DEST), QHeaderView.ResizeMode.Stretch
        )
        for column, width in (
            (Column.SYNC, 54),
            (Column.SHA256, 132),
            (Column.STATUS, 108),
            (Column.SIZE, 92),
        ):
            header.setSectionResizeMode(
                int(column), QHeaderView.ResizeMode.Fixed
            )
            header.resizeSection(int(column), width)
        header.setStretchLastSection(False)
        layout.addWidget(self.table, 1)

        footer = QFrame(card)
        footer.setObjectName("entriesFoot")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(10, 5, 10, 5)
        footer_layout.setSpacing(12)
        self.foot_count = QLabel(footer)
        self.foot_count.setObjectName("entriesFootCount")
        footer_layout.addWidget(self.foot_count, 0)
        footer_layout.addStretch(1)
        footer_layout.addWidget(self._build_legend(footer), 0)
        layout.addWidget(footer)
        return card

    def _build_legend(self, parent: QWidget) -> QWidget:
        legend = QFrame(parent)
        legend.setObjectName("entriesLegend")
        self.legend = legend
        layout = QHBoxLayout(legend)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        for status in _STATUS_ORDER:
            dot = QFrame(legend)
            dot.setObjectName(f"entriesLegend{status.name.title()}")
            dot.setFixedSize(7, 7)
            label = QLabel(legend)
            label.setObjectName(f"entriesLegendLabel{status.name.title()}")
            layout.addWidget(dot)
            layout.addWidget(label)
            layout.addSpacing(6)
            self.legend_labels[status] = label
        return legend

    def _build_empty_card(self, parent: QWidget) -> QWidget:
        self.empty_card = QFrame(parent)
        self.empty_card.setObjectName("entriesEmpty")
        empty_layout = QVBoxLayout(self.empty_card)
        empty_layout.setContentsMargins(24, 22, 24, 22)
        empty_layout.setSpacing(8)
        self.empty_title = QLabel(self.empty_card)
        self.empty_title.setObjectName("entriesEmptyTitle")
        self.empty_body = QLabel(self.empty_card)
        self.empty_body.setObjectName("entriesEmptyBody")
        self.empty_body.setWordWrap(True)
        self.empty_body.setMinimumWidth(0)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.empty_action = QPushButton(self.empty_card)
        self.empty_action.setObjectName("entriesEmptyAction")
        self.empty_import = QPushButton(self.empty_card)
        self.empty_import.setObjectName("entriesEmptyImport")
        actions.addWidget(self.empty_action)
        actions.addWidget(self.empty_import)
        actions.addStretch(1)

        empty_layout.addWidget(self.empty_title)
        empty_layout.addWidget(self.empty_body)
        empty_layout.addLayout(actions)
        return self.empty_card

    def _build_note(self, parent: QWidget) -> QWidget:
        self.note_label = QLabel(parent)
        self.note_label.setObjectName("entriesNote")
        self.note_label.setWordWrap(True)
        self.note_label.setMinimumWidth(0)
        return self.note_label

    def _wire_body(self) -> None:
        """Connect body intent once the whole body exists."""
        self.add_button.clicked.connect(self.open_entry_dialog)
        self.import_button.clicked.connect(self.open_import_dialog)
        self.export_button.clicked.connect(self._on_export_clicked)
        self.delete_button.clicked.connect(self._on_delete_clicked)
        self.empty_action.clicked.connect(self.open_entry_dialog)
        self.empty_import.clicked.connect(self.open_import_dialog)
        self.search_edit.textChanged.connect(self._on_filter_changed)
        self.status_combo.currentIndexChanged.connect(self._on_filter_changed)
        self.table.selectionModel().selectionChanged.connect(
            self._on_selection_changed
        )
        self._delete_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self.table)
        self._delete_shortcut.activated.connect(self._on_delete_clicked)

    # -- controller wiring -------------------------------------------------
    def bind_controller(self, controller: EntriesController) -> None:
        """Attach (or replace) the controller this page renders."""
        self._controller = controller
        self._model.set_controller(controller)
        controller.entriesChanged.connect(self.apply_rows)
        controller.errorOccurred.connect(self.show_issues)
        controller.imported.connect(self._on_imported)
        controller.exported.connect(self._on_exported)
        controller.busyChanged.connect(self.set_busy)
        self.add_button.setEnabled(True)

    @property
    def controller(self) -> EntriesController | None:
        return self._controller

    @property
    def model(self) -> EntriesTableModel:
        return self._model

    # -- data in -----------------------------------------------------------
    def apply_rows(self, rows: Sequence[MapEntry]) -> None:
        """Replace the ledger rows (controller result, GUI thread)."""
        self._model.replace_rows(list(rows))
        self._update_counts()
        self._update_empty_state()

    def show_issues(self, issues: object) -> None:
        """Render ``tuple[ValidationIssue, ...]`` in the issue banner."""
        self._last_issues = tuple(issues or ())  # type: ignore[arg-type]
        if not self._last_issues:
            self.message_label.setText("")
            self.message_label.setVisible(False)
            self.issue_banner.setVisible(False)
            return
        self._set_message(
            issues_text(self._translator, self._last_issues), tone="warning"
        )

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.busy.setVisible(self._busy)
        self._update_empty_state()

    def _update_empty_state(self) -> None:
        rows = self._model.rowCount()
        self.table_card.setVisible(rows > 0)
        self.empty_card.setVisible(rows == 0 and not self._busy)

    def _update_counts(self) -> None:
        counts = self._model.status_counts()
        total = sum(counts.values())
        for status, chip in self.chips.items():
            if status is None:
                label = self._translator.tr(
                    "entries.filter.all", "ALL STATUSES"
                )
                count = total
            else:
                label = self._translator.tr(
                    f"entries.filter.{status.value}", _STATUS_DEFAULTS[status]
                )
                count = counts.get(status, 0)
            chip.setText(f"{label} {count}")
            chip.setAccessibleName(f"{label} ({count})")
        pending = counts.get(EntryStatus.DRAFT, 0) + counts.get(
            EntryStatus.FAILED, 0
        )
        self.foot_count.setText(
            self._translator.tr(
                "entries.foot",
                "{shown} / {total} entries · {pending} pending",
                shown=total,
                total=total,
                pending=pending,
            )
        )

    def _set_message(self, text: str, *, tone: str) -> None:
        self.message_label.setText(text)
        self.message_label.setProperty("tone", tone)
        self.message_label.setVisible(True)
        _repolish(self.message_label)
        self.issue_banner.set_tone(tone)
        self.issue_banner.setVisible(True)

    # -- filters -----------------------------------------------------------
    def _selected_status(self) -> EntryStatus | None:
        raw = self.status_combo.currentData()
        if raw is None:
            return None
        try:
            # QComboBox may hand back the StrEnum as a plain str.
            return EntryStatus(raw)
        except ValueError:  # pragma: no cover - defensive
            return None

    def current_filter(self) -> EntryFilter:
        return EntryFilter(
            status=self._selected_status(),
            search=self.search_edit.text().strip(),
        )

    def refresh(self) -> None:
        """Ask the controller for the current filter (the page's entry point)."""
        if self._controller is not None:
            self._controller.refresh(self.current_filter())

    def on_enter(self) -> None:
        """Called when the page becomes visible (router hook)."""
        self.refresh()

    def _on_filter_changed(self, *_args: object) -> None:
        self._sync_chip_state()
        self.refresh()

    def _on_chip_clicked(self, status: EntryStatus | None) -> None:
        index = 0 if status is None else 1 + _STATUS_ORDER.index(status)
        if self.status_combo.currentIndex() == index:
            self._sync_chip_state()
            return
        self.status_combo.setCurrentIndex(index)

    def _sync_chip_state(self) -> None:
        status = self._selected_status()
        chip = self.chips.get(status, self.chips.get(None))
        if chip is not None:
            chip.setChecked(True)

    def _on_selection_changed(self, *_args: object) -> None:
        self.delete_button.setEnabled(bool(self.selected_entry_ids()))

    # -- selection ---------------------------------------------------------
    def selected_entry_ids(self) -> list[int]:
        model = self.table.selectionModel()
        if model is None:
            return []
        ids: list[int] = []
        for index in model.selectedRows():
            value = index.data(EntryIdRole)
            if isinstance(value, int):
                ids.append(int(value))
        return ids

    # -- actions -----------------------------------------------------------
    def open_entry_dialog(self) -> None:
        dialog = EntryDialog(self._translator, self._controller, parent=self)
        dialog.exec()

    def open_import_dialog(self) -> None:
        dialog = ImportDialog(self._translator, self._controller, parent=self)
        dialog.exec()

    def _on_export_clicked(self) -> None:
        if self._controller is None:
            return
        path = self._ask_export_path()
        if not path:
            return
        self._controller.export_map(path)

    def _ask_export_path(self) -> str | None:
        selected, _selected_filter = QFileDialog.getSaveFileName(
            self,
            self._translator.tr("export.file.dialog_title", "Save the sync map"),
            "sync_map.toml",
            self._translator.tr(
                "export.file.filter", "sync_map.toml (*.toml);;All files (*)"
            ),
        )
        return str(selected) if selected else None

    def _on_delete_clicked(self) -> None:
        if self._controller is None:
            return
        ids = self.selected_entry_ids()
        if not ids:
            return
        if not self._confirm_delete(len(ids)):
            return
        self._controller.delete_entries(ids)

    def _confirm_delete(self, count: int) -> bool:
        answer = QMessageBox.question(
            self,
            self._translator.tr("entries.delete.title", "DELETE ENTRIES"),
            self._translator.tr(
                "entries.delete.body",
                "Remove {count} entry/entries from the local ledger? "
                "Bucket objects are not deleted.",
                count=count,
            ),
        )
        return answer == QMessageBox.StandardButton.Yes

    # -- controller results ------------------------------------------------
    def _on_imported(self, report: object) -> None:
        imported = int(getattr(report, "imported", 0) or 0)
        skipped = int(getattr(report, "skipped", 0) or 0)
        self._set_message(
            self._translator.tr(
                "entries.import.summary",
                "Imported {imported}, skipped {skipped}.",
                imported=imported,
                skipped=skipped,
            ),
            tone="info",
        )

    def _on_exported(self, report: object) -> None:
        entries = int(getattr(report, "entries", 0) or 0)
        path = str(getattr(report, "path", "") or "")
        self._set_message(
            self._translator.tr(
                "entries.export.summary",
                "Exported {entries} entries to {path}.",
                entries=entries,
                path=path,
            ),
            tone="info",
        )

    # -- i18n --------------------------------------------------------------
    def retranslate(self, translator: Translator) -> None:
        """Swap every page string; never recreate a widget."""
        self._translator = translator
        index = f"{self.page_index + 1:02d}"
        self.kicker.setText(
            translator.tr("page.kicker", "SHEET {index} / M0", index=index)
        )
        self.title.setText(translator.tr(self.title_key, self.title_default))
        self.subtitle.setText(
            translator.tr(self.subtitle_key, self.subtitle_default)
        )
        self.setAccessibleName(self.title.text())
        self.setAccessibleDescription(self.subtitle.text())

        if not hasattr(self, "add_button"):
            return
        self.add_button.setText(translator.tr("entries.action.add", "NEW ENTRY"))
        self.import_button.setText(
            translator.tr("entries.action.import", "IMPORT…")
        )
        self.export_button.setText(translator.tr("entries.action.export", "EXPORT…"))
        self.delete_button.setText(
            translator.tr("entries.action.delete", "DELETE")
        )
        self.empty_action.setText(translator.tr("entries.action.add", "NEW ENTRY"))
        self.empty_import.setText(
            translator.tr("entries.action.import", "IMPORT…")
        )
        self.search_edit.setPlaceholderText(
            translator.tr("entries.search.placeholder", "Search key / dest / sha256")
        )
        self.search_edit.setAccessibleName(
            translator.tr("entries.search.aria", "Search entries")
        )
        self.status_combo.setItemText(
            0, translator.tr("entries.filter.all", "ALL STATUSES")
        )
        for position, status in enumerate(_STATUS_ORDER, start=1):
            self.status_combo.setItemText(
                position,
                translator.tr(
                    f"entries.filter.{status.value}", _STATUS_DEFAULTS[status]
                ),
            )
        self.status_combo.setAccessibleName(
            translator.tr("entries.filter.aria", "Filter by status")
        )
        self.table.setAccessibleName(
            translator.tr("entries.table.aria", "Sync map entries")
        )
        for status, label in self.legend_labels.items():
            label.setText(
                translator.tr(
                    f"entries.filter.{status.value}", _STATUS_DEFAULTS[status]
                )
            )
        self.legend.setAccessibleName(
            translator.tr("entries.legend.aria", "Entry status legend")
        )
        self.note_label.setText(
            translator.tr(
                "entries.note",
                "Editing key or dest only flags a re-export; the old remote "
                "object and old local file are never deleted automatically.",
            )
        )
        self.empty_title.setText(
            translator.tr("entries.empty.title", "NO ENTRIES YET")
        )
        self.empty_body.setText(
            translator.tr(
                "entries.empty.body",
                "Add an entry or import a sync_map.toml; nothing is uploaded here.",
            )
        )
        self._model.retranslate(translator)
        self._update_counts()
        self.show_issues(self._last_issues)


__all__ = ["EntriesView", "StatusPillDelegate"]
