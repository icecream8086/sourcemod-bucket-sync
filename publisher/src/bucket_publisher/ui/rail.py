"""Left rail: the five-sheet index with optional count badges and a pipeline block.

A ``QListWidget`` drives navigation (not five checkable buttons: that would put
five tab stops in the rail). Each row is an item widget with a two-line label, a
3px signal-coloured bar for the selected sheet and an optional mono count badge.

The bottom ``PIPELINE`` readout is *injected* by the composition root:
``set_pipeline(pending, queued, failed)`` shows the block and
``set_pipeline(0, 0, 0)`` hides it again, so the shell never invents queue
numbers. Badges follow the same rule (``set_badges`` / ``clear_badges``), and
both default to empty, which keeps the rail exactly as wide as before.
"""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QRegion
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..constants import RAIL_ITEM_HEIGHT, RAIL_WIDTH
from .i18n.translator import Translator

# (locale key, English default) - numbers are layout, not translatable text.
NAV_ITEMS: tuple[tuple[str, str], ...] = (
    ("nav.overview", "OVERVIEW"),
    ("nav.entries", "ENTRIES"),
    ("nav.upload", "UPLOAD"),
    ("nav.sources", "SOURCES"),
    ("nav.settings", "SETTINGS"),
)

#: Sheet ids used as string keys by ``set_badges`` (same order as ``NAV_ITEMS``).
PAGE_IDS: tuple[str, ...] = (
    "overview",
    "entries",
    "upload",
    "sources",
    "settings",
)

PIPELINE_DEFAULTS = {
    "title": "PIPELINE",
    "pending": "PENDING",
    "queued": "QUEUED",
    "failed": "FAILED",
}


def _localized(translator: Translator, key: str, default: str) -> str:
    """Locale text when the pack knows ``key``, else the field-ops stamp.

    ``rail.pipeline*`` are new keys the lead may add to the locale packs later;
    avoiding ``tr`` while unknown keeps ``Translator.missing_keys()`` empty
    (CI asserts it) instead of logging a warning for every retranslate.
    """
    if key in translator.keys():
        return translator.tr(key, default)
    return default


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def badge_index(key: int | str) -> int | None:
    """Map a ``set_badges`` key (index, page id or locale key) to a sheet index."""
    if isinstance(key, int):
        return key if 0 <= key < len(NAV_ITEMS) else None
    text = str(key).strip()
    if not text:
        return None
    if text.isdigit():
        index = int(text)
        return index if 0 <= index < len(NAV_ITEMS) else None
    if text in PAGE_IDS:
        return PAGE_IDS.index(text)
    for index, (nav_key, _default) in enumerate(NAV_ITEMS):
        if text == nav_key or text == nav_key.removeprefix("nav."):
            return index
    return None


class RailItem(QWidget):
    """One rail row: 3px accent bar + sheet number + sheet name + count badge."""

    def __init__(self, number: str, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("railItem")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # Let the QListWidget (not the row widget) receive the click.
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setProperty("selected", False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(RAIL_ITEM_HEIGHT)
        self._badge_text = ""

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 14, 0)
        row.setSpacing(0)

        self._bar = QFrame(self)
        self._bar.setObjectName("railItemBar")
        self._bar.setFixedWidth(3)
        self._bar.setProperty("selected", False)

        body = QWidget(self)
        body.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        column = QVBoxLayout(body)
        column.setContentsMargins(15, 10, 8, 10)
        column.setSpacing(3)

        self._number = QLabel(number, body)
        self._number.setObjectName("railNumber")
        self._name = QLabel(name, body)
        self._name.setObjectName("railItemName")

        column.addWidget(self._number)
        column.addWidget(self._name)
        column.addStretch(1)

        self.badge = QLabel(self)
        self.badge.setObjectName("railBadge")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.badge.hide()

        row.addWidget(self._bar)
        row.addWidget(body, 1)
        row.addSpacing(8)
        row.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_name(self, number: str, name: str) -> None:
        self._number.setText(number)
        self._name.setText(name)

    def set_badge(self, text: str | None) -> None:
        """Show a mono count pill; an empty/``None`` value hides it again."""
        self._badge_text = ("" if text is None else str(text)).strip()
        self.badge.setText(self._badge_text)
        self.badge.setVisible(bool(self._badge_text))
        if not self._badge_text:
            self.badge.hide()

    def set_selected(self, selected: bool) -> None:
        if bool(self.property("selected")) == selected:
            return
        self.setProperty("selected", selected)
        self._bar.setProperty("selected", selected)
        for widget in (self, self._bar):
            style = widget.style()
            style.unpolish(widget)
            style.polish(widget)
        for label in (self._number, self._name, self.badge):
            style = label.style()
            style.unpolish(label)
            style.polish(label)
        self.update()

    @property
    def number_text(self) -> str:
        return self._number.text()

    @property
    def name_text(self) -> str:
        return self._name.text()

    @property
    def badge_text(self) -> str:
        return self._badge_text


class _RailGrid(QWidget):
    """Transparent gray-white survey grid drawn above the rail content."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._color = QColor("#0DF1EBDD")
        self.step = 22

    def set_color(self, value: str) -> None:
        color = QColor(str(value))
        if color.isValid():
            self._color = color
            self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt signature
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        region = QRegion(self.rect())
        parent = self.parent()
        if isinstance(parent, RailNav):
            index = parent.current_index()
            if 0 <= index < len(parent._items):
                row = parent._items[index]
                top_left = row.mapTo(self, QPoint(0, 0))
                # The selected sheet is an opaque "paper" card in the prototype;
                # do not draw the survey grid across it.
                region = region.subtracted(QRegion(QRect(top_left, row.size())))
        painter.setClipRegion(region)
        painter.setPen(QPen(self._color, 1))
        width, height = self.width(), self.height()
        for x in range(0, width, self.step):
            painter.drawLine(x, 0, x, height)
        for y in range(0, height, self.step):
            painter.drawLine(0, y, width, y)
        painter.end()


class RailNav(QFrame):
    """Sheet index frame (fixed width): head, five rows, pipeline block, foot."""

    navigateRequested = Signal(int)

    def __init__(self, translator: Translator, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("rail")
        self.setFixedWidth(RAIL_WIDTH)
        self._syncing = False
        self._items: list[RailItem] = []
        self._translator = translator
        self._pipeline_counts: tuple[int, int, int] = (0, 0, 0)

        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)

        # -- head: SHEET INDEX + total ------------------------------------
        self.head = QFrame(self)
        self.head.setObjectName("railHead")
        self.head.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        head_row = QHBoxLayout(self.head)
        head_row.setContentsMargins(18, 20, 18, 10)
        head_row.setSpacing(8)

        self.kicker = QLabel(self.head)
        self.kicker.setObjectName("railKicker")
        self.kicker.setMinimumWidth(0)
        self.total = QLabel(self.head)
        self.total.setObjectName("railTotal")
        head_row.addWidget(self.kicker, 1)
        head_row.addWidget(self.total, 0)

        # -- rows ----------------------------------------------------------
        self.list = QListWidget(self)
        self.list.setObjectName("railList")
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setUniformItemSizes(True)
        self.list.setTabKeyNavigation(False)
        self.list.setMinimumHeight(0)
        # Let the rail's painted survey grid show through the viewport instead
        # of the scroll area's opaque palette Base fill.
        self.list.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.list.viewport().setAutoFillBackground(False)
        self.list.viewport().setAttribute(
            Qt.WidgetAttribute.WA_TranslucentBackground, True
        )

        for index, (key, default) in enumerate(NAV_ITEMS):
            item = QListWidgetItem()
            item.setSizeHint(QSize(RAIL_WIDTH, RAIL_ITEM_HEIGHT))
            self.list.addItem(item)
            widget = RailItem(f"{index + 1:02d}", default)
            self.list.setItemWidget(item, widget)
            self._items.append(widget)

        # -- pipeline readout (hidden until the lead injects counts) -------
        self.pipeline_block = QFrame(self)
        self.pipeline_block.setObjectName("railPipeline")
        self.pipeline_block.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.pipeline_block.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        pipeline_col = QVBoxLayout(self.pipeline_block)
        pipeline_col.setContentsMargins(18, 12, 18, 6)
        pipeline_col.setSpacing(4)

        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.pipeline_title = QLabel(self.pipeline_block)
        self.pipeline_title.setObjectName("railPipelineTitle")
        pipeline_rule = QFrame(self.pipeline_block)
        pipeline_rule.setObjectName("railPipelineRule")
        pipeline_rule.setFixedHeight(1)
        pipeline_rule.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        title_row.addWidget(self.pipeline_title, 0)
        title_row.addWidget(pipeline_rule, 1)

        pipeline_col.addLayout(title_row)

        self._pipeline_labels: dict[str, tuple[QLabel, QLabel]] = {}
        for key in ("pending", "queued", "failed"):
            row = QHBoxLayout()
            row.setSpacing(8)
            name = QLabel(self.pipeline_block)
            name.setObjectName("railPipelineLabel")
            value = QLabel("0", self.pipeline_block)
            value.setObjectName(f"rail{key.capitalize()}Value")
            value.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            row.addWidget(name, 1)
            row.addWidget(value, 0)
            pipeline_col.addLayout(row)
            self._pipeline_labels[key] = (name, value)

        self.pending_value = self._pipeline_labels["pending"][1]
        self.queued_value = self._pipeline_labels["queued"][1]
        self.failed_value = self._pipeline_labels["failed"][1]

        self.foot = QLabel(self)
        self.foot.setObjectName("railFoot")
        self.foot.setWordWrap(True)

        column.addWidget(self.head)
        column.addWidget(self.list, 1)
        column.addWidget(self.pipeline_block)
        column.addWidget(self.foot)

        self._grid_overlay = _RailGrid(self)
        self._grid_overlay.setGeometry(self.rect())
        self._grid_overlay.show()
        self._grid_overlay.raise_()

        self.list.currentRowChanged.connect(self._on_current_row_changed)
        self.list.setCurrentRow(0)
        self.pipeline_block.hide()
        self.retranslate(translator)

    # -- API ---------------------------------------------------------------
    def set_grid_color(self, value: str) -> None:
        """Theme-injected gray-white survey-grid colour."""
        self._grid_overlay.set_color(str(value))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt signature
        super().resizeEvent(event)
        self._grid_overlay.setGeometry(self.rect())
        self._grid_overlay.raise_()

    def count(self) -> int:
        return self.list.count()

    def current_index(self) -> int:
        return self.list.currentRow()

    def set_current_index(self, index: int, *, emit: bool = False) -> None:
        """Select ``index`` without bouncing back through the router."""
        if not 0 <= index < self.list.count():
            return
        self._syncing = True
        try:
            self.list.setCurrentRow(index)
        finally:
            self._syncing = False
        if emit:
            self.navigateRequested.emit(index)

    def items(self) -> tuple[RailItem, ...]:
        return tuple(self._items)

    # -- injected readouts -------------------------------------------------
    def set_badges(self, mapping: Mapping[int | str, str]) -> int:
        """Replace every row badge from ``{index | page id | nav key: text}``.

        Returns the number of keys that mapped to a row; an empty mapping and
        ``clear_badges()`` both leave the rail badge-free.
        """
        assigned: dict[int, str] = {}
        for key, text in (mapping or {}).items():
            index = badge_index(key)
            if index is None:
                continue
            assigned[index] = ("" if text is None else str(text)).strip()
        for index, item in enumerate(self._items):
            item.set_badge(assigned.get(index, ""))
        return len(assigned)

    def clear_badges(self) -> None:
        for item in self._items:
            item.set_badge(None)

    def set_pipeline(self, pending: int, queued: int, failed: int) -> None:
        """Inject PENDING / QUEUED / FAILED counts; all-zero hides the block."""
        values = (
            max(0, int(pending)),
            max(0, int(queued)),
            max(0, int(failed)),
        )
        self._pipeline_counts = values
        for key, value in zip(("pending", "queued", "failed"), values):
            _name, label = self._pipeline_labels[key]
            label.setText(str(value))
        self.failed_value.setProperty("tone", "warn" if values[2] else "normal")
        _repolish(self.failed_value)
        self.pipeline_block.setVisible(any(values))

    def pipeline(self) -> tuple[int, int, int]:
        """The injected ``(pending, queued, failed)`` triple (defaults 0,0,0)."""
        return self._pipeline_counts

    def _on_current_row_changed(self, row: int) -> None:
        for index, widget in enumerate(self._items):
            widget.set_selected(index == row)
        if row >= 0 and not self._syncing:
            self.navigateRequested.emit(row)

    def retranslate(self, translator: Translator) -> None:
        self._translator = translator
        self.kicker.setText(translator.tr("nav.index", "SHEET INDEX"))
        self.total.setText(f"{self.count():02d}")
        self.foot.setText(translator.tr("nav.foot", "M0 SKELETON - 5 SHEETS"))
        self.pipeline_title.setText(
            _localized(translator, "rail.pipeline", PIPELINE_DEFAULTS["title"])
        )
        for key in ("pending", "queued", "failed"):
            name_label, _value = self._pipeline_labels[key]
            name_label.setText(
                _localized(
                    translator, f"rail.pipeline.{key}", PIPELINE_DEFAULTS[key]
                )
            )
        self.setAccessibleName(translator.tr("nav.aria", "Sheet index"))
        for index, (key, default) in enumerate(NAV_ITEMS):
            self._items[index].set_name(f"{index + 1:02d}", translator.tr(key, default))
