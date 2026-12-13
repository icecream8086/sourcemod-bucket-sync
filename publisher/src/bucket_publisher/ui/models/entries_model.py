"""``EntriesTableModel``: the read-only ledger projection of ``MapEntry`` rows.

UI-LAYER section 3 in the task-6 column order (``key / dest / sync / sha256 /
status / size``):

* ``DisplayRole`` returns *already formatted* text; every label comes from
  ``Translator.tr`` with a stable key and an inline English default, so no raw
  i18n key name is ever visible.
* ``EntryIdRole`` (``Qt.UserRole``) returns the entry id on **every** column, so
  a delegate/selection handler never has to walk the source model.
* ``SYNC`` is the only clickable cell: ``CheckStateRole`` is drawn as a
  checkbox and ``setData`` forwards ``(entry_id, enabled)`` to the controller.
  The model never mutates a row itself -- the controller refreshes the rows and
  :meth:`replace_rows` publishes the authoritative list.
* ``retranslate`` only re-emits ``dataChanged``/``headerDataChanged``; widgets
  are never rebuilt (UI-LAYER section 7).

The effective destination is derived with the pure ``domain.dest`` function and
cached per row, so painting does no I/O and calls no service.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Any, Sequence

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt

from ...domain.dest import resolve_dest
from ..format import EM_DASH, short_sha
from ...domain.models import EntryStatus, MapEntry
from ..i18n.translator import Translator
from .issues import EM_DASH

#: Extra item roles (stable ints so a delegate/QML side can rely on them).
EntryIdRole = int(Qt.ItemDataRole.UserRole)
RawValueRole = EntryIdRole + 1
StatusRole = EntryIdRole + 2
SortRole = EntryIdRole + 3

COLUMN_COUNT = 6

_SIZE_UNITS: tuple[tuple[str, int], ...] = (
    ("GiB", 1024 ** 3),
    ("MiB", 1024 ** 2),
    ("KiB", 1024),
)


class Column(IntEnum):
    """Visual order of the ledger columns (task-6 contract)."""

    KEY = 0
    DEST = 1
    SYNC = 2
    SHA256 = 3
    STATUS = 4
    SIZE = 5


_HEADER_KEYS: dict[Column, tuple[str, str]] = {
    Column.KEY: ("entries.th.key", "KEY"),
    Column.DEST: ("entries.th.dest", "DEST"),
    Column.SYNC: ("entries.th.sync", "SYNC"),
    Column.SHA256: ("entries.th.sha256", "SHA256"),
    Column.STATUS: ("entries.th.status", "STATUS"),
    Column.SIZE: ("entries.th.size", "SIZE"),
}

_STATUS_DEFAULTS: dict[EntryStatus, str] = {
    EntryStatus.DRAFT: "DRAFT",
    EntryStatus.UPLOADED: "UPLOADED",
    EntryStatus.FAILED: "FAILED",
    EntryStatus.DISABLED: "DISABLED",
}

_STATUS_TIPS: dict[EntryStatus, str] = {
    EntryStatus.DRAFT: "Draft: not exported until it is uploaded.",
    EntryStatus.UPLOADED: "Uploaded: may be exported.",
    EntryStatus.FAILED: "Failed: fix it (or disable it) before exporting.",
    EntryStatus.DISABLED: "Disabled: exported with sync = false.",
}


def format_size(size: int | None) -> str:
    """``12.4 MiB`` style; ``None`` (imported, unbound) renders as ``—``."""
    if size is None:
        return EM_DASH
    value = int(size)
    for unit, factor in _SIZE_UNITS:
        if value >= factor:
            return f"{value / factor:.1f} {unit}"
    return f"{value} B"


def _check_state(value: Any) -> bool:
    """Accept both ``Qt.CheckState`` and a plain ``bool`` from a delegate."""
    if isinstance(value, bool):
        return value
    try:
        return Qt.CheckState(value) == Qt.CheckState.Checked
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return bool(value)


class EntriesTableModel(QAbstractTableModel):
    """Read-only projection of the sync-map ledger for one profile."""

    def __init__(
        self,
        translator: Translator,
        controller: object | None = None,
        parent: object | None = None,
    ) -> None:
        super().__init__(parent)
        self._translator = translator
        self._controller = controller
        self._rows: list[MapEntry] = []
        self._resolved: list[str] = []

    # -- wiring ------------------------------------------------------------
    def set_controller(self, controller: object | None) -> None:
        """Attach the controller used by :meth:`setData` (never stored in rows)."""
        self._controller = controller

    @property
    def controller(self) -> object | None:
        return self._controller

    # -- Qt model API ------------------------------------------------------
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802 - Qt
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return COLUMN_COUNT

    def headerData(  # noqa: N802 - Qt override
        self,
        section: int,
        orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            try:
                column = Column(section)
            except ValueError:  # pragma: no cover - out of range
                return None
            key, default = _HEADER_KEYS[column]
            return self._translator.tr(key, default)
        if role == Qt.ItemDataRole.TextAlignmentRole:
            try:
                column = Column(section)
            except ValueError:  # pragma: no cover - out of range
                return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            if column == Column.SIZE:
                return int(
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                )
            if column == Column.SYNC:
                return int(
                    Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
                )
            return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ToolTipRole:
            try:
                column = Column(section)
            except ValueError:  # pragma: no cover - out of range
                return None
            key, default = _HEADER_KEYS[column]
            return self._translator.tr(f"{key}.tip", f"{default} column")
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        base = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        if index.column() == int(Column.SYNC):
            # The docs keep every edit modal except the SYNC checkbox.
            return (
                base
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEditable
            )
        return base

    def data(
        self,
        index: QModelIndex,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> Any:
        if not index.isValid():
            return None
        row = index.row()
        if row < 0 or row >= len(self._rows):
            return None
        entry = self._rows[row]
        column = index.column()

        if role == EntryIdRole:
            return entry.id
        if role == StatusRole:
            return entry.status
        if role == RawValueRole:
            return self._raw_value(entry, row, column)
        if role == SortRole:
            return self._sort_value(entry, row, column)
        if role == Qt.ItemDataRole.DisplayRole:
            return self._display(entry, row, column)
        if role == Qt.ItemDataRole.EditRole:
            return self._edit_value(entry, column)
        if role == Qt.ItemDataRole.CheckStateRole and column == int(Column.SYNC):
            return (
                Qt.CheckState.Checked if entry.sync else Qt.CheckState.Unchecked
            )
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return self._alignment(column)
        if role == Qt.ItemDataRole.ToolTipRole:
            return self._tooltip(entry, row, column)
        return None

    def setData(  # noqa: N802 - Qt override
        self,
        index: QModelIndex,
        value: Any,
        role: int = Qt.ItemDataRole.EditRole,
    ) -> bool:
        """Forward the ``SYNC`` toggle to the controller; never mutate the row."""
        if not index.isValid() or index.column() != int(Column.SYNC):
            return False
        if role not in (
            Qt.ItemDataRole.CheckStateRole,
            Qt.ItemDataRole.EditRole,
        ):
            return False
        entry = self._rows[index.row()]
        if entry.id is None or self._controller is None:
            return False
        setter = getattr(self._controller, "set_sync", None)
        if setter is None:  # pragma: no cover - defensive
            return False
        setter(int(entry.id), _check_state(value))
        return True

    # -- population --------------------------------------------------------
    def replace_rows(self, rows: Sequence[MapEntry]) -> None:
        """Replace the whole ledger (``beginResetModel``/``endResetModel``)."""
        self.beginResetModel()
        self._rows = list(rows)
        self._resolved = [
            resolve_dest(entry.dest, entry.key)[0] for entry in self._rows
        ]
        self.endResetModel()

    def retranslate(self, translator: Translator) -> None:
        """Swap the language: re-emit model data, never touch a widget."""
        self._translator = translator
        if self._rows:
            self.dataChanged.emit(
                self.index(0, 0),
                self.index(len(self._rows) - 1, COLUMN_COUNT - 1),
                [
                    Qt.ItemDataRole.DisplayRole,
                    Qt.ItemDataRole.EditRole,
                    Qt.ItemDataRole.ToolTipRole,
                    Qt.ItemDataRole.TextAlignmentRole,
                ],
            )
        self.headerDataChanged.emit(
            Qt.Orientation.Horizontal, 0, COLUMN_COUNT - 1
        )

    # -- accessors ---------------------------------------------------------
    def rows(self) -> tuple[MapEntry, ...]:
        return tuple(self._rows)

    def entry_at(self, row: int) -> MapEntry | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def entry_id_at(self, row: int) -> int | None:
        entry = self.entry_at(row)
        return None if entry is None else entry.id

    def row_for_id(self, entry_id: int) -> int:
        for row, entry in enumerate(self._rows):
            if entry.id is not None and int(entry.id) == int(entry_id):
                return row
        return -1

    def status_counts(self) -> dict[EntryStatus, int]:
        counts = {status: 0 for status in EntryStatus}
        for entry in self._rows:
            counts[entry.status] = counts.get(entry.status, 0) + 1
        return counts

    def resolved_dest_at(self, row: int) -> str:
        if 0 <= row < len(self._resolved):
            return self._resolved[row]
        return ""

    def column_key(self, column: int) -> str:
        try:
            return _HEADER_KEYS[Column(column)][0]
        except ValueError:  # pragma: no cover - out of range
            return ""

    # -- per-column rendering ---------------------------------------------
    def _raw_value(self, entry: MapEntry, row: int, column: int) -> Any:
        if column == int(Column.KEY):
            return entry.key
        if column == int(Column.DEST):
            return entry.dest
        if column == int(Column.SYNC):
            return entry.sync
        if column == int(Column.SHA256):
            return entry.sha256
        if column == int(Column.STATUS):
            return entry.status.value
        if column == int(Column.SIZE):
            return entry.size
        return None  # pragma: no cover - out of range

    def _sort_value(self, entry: MapEntry, row: int, column: int) -> Any:
        if column == int(Column.KEY):
            return entry.key.lower()
        if column == int(Column.DEST):
            return self._resolved[row].lower()
        if column == int(Column.SYNC):
            return 1 if entry.sync else 0
        if column == int(Column.SHA256):
            return (entry.sha256 or "").lower()
        if column == int(Column.STATUS):
            return list(EntryStatus).index(entry.status)
        if column == int(Column.SIZE):
            return -1 if entry.size is None else int(entry.size)
        return 0  # pragma: no cover - out of range

    def _display(self, entry: MapEntry, row: int, column: int) -> str:
        if column == int(Column.KEY):
            return entry.key
        if column == int(Column.DEST):
            resolved = self._resolved[row]
            if resolved:
                return resolved
            return self._translator.tr(
                "entries.cell.dest.invalid", "invalid destination"
            )
        if column == int(Column.SYNC):
            # The checkbox is drawn from CheckStateRole; no duplicate text.
            return ""
        if column == int(Column.SHA256):
            return short_sha(entry.sha256)
        if column == int(Column.STATUS):
            return self._translator.tr(
                f"entries.status.{entry.status.value}",
                _STATUS_DEFAULTS[entry.status],
            )
        if column == int(Column.SIZE):
            return format_size(entry.size)
        return ""  # pragma: no cover - out of range

    def _edit_value(self, entry: MapEntry, column: int) -> Any:
        if column == int(Column.KEY):
            return entry.key
        if column == int(Column.DEST):
            return entry.dest or ""
        if column == int(Column.SYNC):
            return bool(entry.sync)
        return None

    def _alignment(self, column: int) -> int:
        vertical = int(Qt.AlignmentFlag.AlignVCenter)
        if column == int(Column.SIZE):
            return vertical | int(Qt.AlignmentFlag.AlignRight)
        if column == int(Column.SYNC):
            return vertical | int(Qt.AlignmentFlag.AlignHCenter)
        return vertical | int(Qt.AlignmentFlag.AlignLeft)

    def _tooltip(self, entry: MapEntry, row: int, column: int) -> str:
        if column == int(Column.KEY):
            return entry.key
        if column == int(Column.DEST):
            resolved = self._resolved[row] or EM_DASH
            raw = entry.dest or self._translator.tr(
                "entries.cell.dest.omitted", "(omitted: derived from the key)"
            )
            raw_label = self._translator.tr("entries.cell.dest.raw", "raw")
            return f"{resolved}\n{raw_label}: {raw}"
        if column == int(Column.SYNC):
            return self._translator.tr(
                "entries.cell.sync.tip",
                "Enabled entries are exported once uploaded; off keeps this row local.",
            )
        if column == int(Column.SHA256):
            if not entry.sha256:
                return self._translator.tr(
                    "entries.cell.sha.missing", "Not measured yet."
                )
            return entry.sha256
        if column == int(Column.STATUS):
            return self._translator.tr(
                f"entries.status.{entry.status.value}.tip",
                _STATUS_TIPS[entry.status],
            )
        if column == int(Column.SIZE):
            if entry.size is None:
                return self._translator.tr(
                    "entries.cell.size.unbound", "No local file bound."
                )
            exact = self._translator.tr(
                "entries.cell.size.exact", "{bytes} bytes", bytes=int(entry.size)
            )
            return exact
        return ""  # pragma: no cover - out of range


__all__ = [
    "COLUMN_COUNT",
    "Column",
    "EntriesTableModel",
    "EntryIdRole",
    "RawValueRole",
    "SortRole",
    "StatusRole",
    "format_size",
]
