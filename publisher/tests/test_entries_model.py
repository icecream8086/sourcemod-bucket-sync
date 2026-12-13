"""``EntriesTableModel`` contract: columns, roles, reset, retranslate, SYNC.

UI-LAYER section 3 + task-6: the model is a read-only projection; the only
mutation it may trigger is the SYNC checkbox forwarding to the controller.
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt

from bucket_publisher.domain.models import EntryStatus
from bucket_publisher.ui.models.entries_model import (
    COLUMN_COUNT,
    Column,
    EntriesTableModel,
    EntryIdRole,
    RawValueRole,
    SortRole,
    StatusRole,
    format_size,
)
from ui_fakes import FakeEntriesController, make_entry, translator


@pytest.fixture
def tr():
    return translator()


def build_model(tr, rows=None, controller=None) -> EntriesTableModel:
    model = EntriesTableModel(tr, controller)
    model.replace_rows(list(rows or []))
    return model


def index(model: EntriesTableModel, row: int, column: int):
    return model.index(row, column)


def test_row_and_column_count(tr) -> None:
    model = build_model(tr, [make_entry(1), make_entry(2, "maps/two.bsp")])
    assert model.rowCount() == 2
    assert model.columnCount() == COLUMN_COUNT == 6
    assert [column for column in Column] == [
        Column.KEY,
        Column.DEST,
        Column.SYNC,
        Column.SHA256,
        Column.STATUS,
        Column.SIZE,
    ]
    # Invalid parents mean "has children": a table has none.
    assert model.rowCount(index(model, 0, 0)) == 0
    assert model.columnCount(index(model, 0, 0)) == 0


def test_entry_id_role_on_every_column(tr) -> None:
    model = build_model(tr, [make_entry(7)])
    for column in range(COLUMN_COUNT):
        assert model.data(index(model, 0, column), EntryIdRole) == 7


def test_display_values(tr) -> None:
    row = make_entry(
        3,
        "maps/c1m1_hotel.bsp",
        sha256="0123456789abcdef" * 4,
        size=13_002_342,
        status=EntryStatus.UPLOADED,
    )
    model = build_model(tr, [row])

    key_text = model.data(index(model, 0, int(Column.KEY)))
    assert key_text == "maps/c1m1_hotel.bsp"
    assert "entries.th." not in key_text  # a key name is never displayed

    # dest is the derived value (no explicit dest stored)
    dest_text = model.data(index(model, 0, int(Column.DEST)))
    assert dest_text == "left4dead2/addons/c1m1_hotel.bsp"

    assert model.data(index(model, 0, int(Column.SYNC))) == ""

    sha_text = model.data(index(model, 0, int(Column.SHA256)))
    assert len(sha_text) < 64 and "…" in sha_text
    assert sha_text.startswith("01234567")
    assert sha_text.endswith("cdef")

    status_text = model.data(index(model, 0, int(Column.STATUS)))
    assert status_text
    assert status_text != "entries.status.uploaded"

    size_text = model.data(index(model, 0, int(Column.SIZE)))
    assert size_text.startswith("12.4")
    assert "MiB" in size_text


def test_unbound_size_and_sha_render_as_dash(tr) -> None:
    model = build_model(tr, [make_entry(4, size=None, sha256=None)])
    assert model.data(index(model, 0, int(Column.SIZE))) == "—"
    assert model.data(index(model, 0, int(Column.SHA256))) == "—"
    assert model.data(index(model, 0, int(Column.SIZE)), Qt.ItemDataRole.ToolTipRole)


def test_sync_check_state_and_flags(tr) -> None:
    model = build_model(tr, [make_entry(5, sync=False)])
    sync_index = index(model, 0, int(Column.SYNC))
    assert model.data(sync_index, Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Unchecked
    flags = model.flags(sync_index)
    assert flags & Qt.ItemFlag.ItemIsUserCheckable
    assert flags & Qt.ItemFlag.ItemIsEditable

    other = index(model, 0, int(Column.KEY))
    assert not (model.flags(other) & Qt.ItemFlag.ItemIsUserCheckable)
    assert not (model.flags(other) & Qt.ItemFlag.ItemIsEditable)
    assert model.data(other, Qt.ItemDataRole.CheckStateRole) is None


def test_sync_checkbox_forwards_to_controller_only(tr) -> None:
    controller = FakeEntriesController()
    row = make_entry(9, sync=True)
    model = build_model(tr, [row], controller)

    assert model.setData(
        index(model, 0, int(Column.SYNC)), Qt.CheckState.Unchecked,
        Qt.ItemDataRole.CheckStateRole,
    )
    assert controller.calls_named("set_sync") == [("set_sync", (9, False), {})]
    # The model did not mutate the row: the controller refresh is authoritative.
    assert model.rows() == (row,)
    assert model.data(index(model, 0, int(Column.SYNC)), Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked


def test_set_data_rejects_other_columns_and_roles(tr) -> None:
    controller = FakeEntriesController()
    model = build_model(tr, [make_entry(9)], controller)
    assert not model.setData(index(model, 0, int(Column.KEY)), "other/key", Qt.ItemDataRole.EditRole)
    assert not model.setData(index(model, 0, int(Column.SYNC)), False, Qt.ItemDataRole.DisplayRole)
    # Without a controller the checkbox cannot be changed either.
    passive = build_model(tr, [make_entry(9)])
    assert not passive.setData(index(passive, 0, int(Column.SYNC)), False, Qt.ItemDataRole.EditRole)
    assert controller.calls == []


def test_edit_role_and_raw_role(tr) -> None:
    row = make_entry(2, dest="left4dead2/custom/a.bsp", sync=False)
    model = build_model(tr, [row])
    assert model.data(index(model, 0, int(Column.KEY)), Qt.ItemDataRole.EditRole) == row.key
    assert model.data(index(model, 0, int(Column.DEST)), Qt.ItemDataRole.EditRole) == row.dest
    assert model.data(index(model, 0, int(Column.SYNC)), Qt.ItemDataRole.EditRole) is False
    assert model.data(index(model, 0, int(Column.SYNC)), RawValueRole) is False
    assert model.data(index(model, 0, int(Column.SIZE)), RawValueRole) == row.size
    assert model.data(index(model, 0, int(Column.STATUS)), StatusRole) is EntryStatus.DRAFT
    assert model.data(index(model, 0, int(Column.STATUS)), RawValueRole) == "draft"


def test_tooltips_show_full_values(tr) -> None:
    sha = "f" * 64
    row = make_entry(1, sha256=sha, size=12_345, dest="left4dead2/addons/raw.bsp")
    model = build_model(tr, [row])
    assert model.data(index(model, 0, int(Column.KEY)), Qt.ItemDataRole.ToolTipRole) == row.key
    sha_tip = model.data(index(model, 0, int(Column.SHA256)), Qt.ItemDataRole.ToolTipRole)
    assert sha_tip == sha
    size_tip = model.data(index(model, 0, int(Column.SIZE)), Qt.ItemDataRole.ToolTipRole)
    assert "12345" in size_tip
    dest_tip = model.data(index(model, 0, int(Column.DEST)), Qt.ItemDataRole.ToolTipRole)
    assert "left4dead2/addons/raw.bsp" in dest_tip
    sync_tip = model.data(index(model, 0, int(Column.SYNC)), Qt.ItemDataRole.ToolTipRole)
    assert sync_tip


def test_alignment(tr) -> None:
    model = build_model(tr, [make_entry(1)])
    size_align = model.data(index(model, 0, int(Column.SIZE)), Qt.ItemDataRole.TextAlignmentRole)
    key_align = model.data(index(model, 0, int(Column.KEY)), Qt.ItemDataRole.TextAlignmentRole)
    sync_align = model.data(index(model, 0, int(Column.SYNC)), Qt.ItemDataRole.TextAlignmentRole)
    assert size_align & int(Qt.AlignmentFlag.AlignRight)
    assert key_align & int(Qt.AlignmentFlag.AlignLeft)
    assert sync_align & int(Qt.AlignmentFlag.AlignHCenter)


def test_header_alignment_matches_columns(tr) -> None:
    model = EntriesTableModel(tr)
    size_align = model.headerData(
        int(Column.SIZE), Qt.Orientation.Horizontal, Qt.ItemDataRole.TextAlignmentRole
    )
    key_align = model.headerData(
        int(Column.KEY), Qt.Orientation.Horizontal, Qt.ItemDataRole.TextAlignmentRole
    )
    sync_align = model.headerData(
        int(Column.SYNC), Qt.Orientation.Horizontal, Qt.ItemDataRole.TextAlignmentRole
    )
    assert size_align & int(Qt.AlignmentFlag.AlignRight)
    assert key_align & int(Qt.AlignmentFlag.AlignLeft)
    assert sync_align & int(Qt.AlignmentFlag.AlignHCenter)


def test_headers_are_translated_and_never_key_names(tr) -> None:
    model = EntriesTableModel(tr)
    headers = [
        model.headerData(column, Qt.Orientation.Horizontal) for column in range(COLUMN_COUNT)
    ]
    assert all(isinstance(text, str) and text for text in headers)
    assert all("entries.th." not in text for text in headers)
    assert len(set(headers)) == COLUMN_COUNT


def test_replace_rows_emits_reset(qtbot, tr) -> None:
    model = build_model(tr, [make_entry(1)])
    with qtbot.waitSignal(model.modelReset, timeout=1000):
        model.replace_rows([make_entry(2), make_entry(3, "maps/three.bsp")])
    assert model.rowCount() == 2
    assert [entry.id for entry in model.rows()] == [2, 3]


def test_retranslate_emits_data_and_header_changes(qtbot, tr) -> None:
    model = build_model(tr, [make_entry(1)])
    english = translator("en-US")
    with qtbot.waitSignal(model.headerDataChanged, timeout=1000):
        with qtbot.waitSignal(model.dataChanged, timeout=1000):
            model.retranslate(english)
    header = model.headerData(0, Qt.Orientation.Horizontal)
    assert header and "entries.th." not in header
    # Empty model: only the header signal is required (no rows to re-emit).
    empty = build_model(tr)
    with qtbot.waitSignal(empty.headerDataChanged, timeout=1000):
        empty.retranslate(english)


def test_accessors_and_status_counts(tr) -> None:
    rows = [
        make_entry(11, status=EntryStatus.DRAFT),
        make_entry(12, "maps/two.bsp", status=EntryStatus.UPLOADED),
        make_entry(13, "maps/three.bsp", status=EntryStatus.UPLOADED),
    ]
    model = build_model(tr, rows)
    assert model.entry_at(0).id == 11
    assert model.entry_at(99) is None
    assert model.entry_id_at(1) == 12
    assert model.entry_id_at(99) is None
    assert model.row_for_id(13) == 2
    assert model.row_for_id(999) == -1
    counts = model.status_counts()
    assert counts[EntryStatus.DRAFT] == 1
    assert counts[EntryStatus.UPLOADED] == 2
    assert counts[EntryStatus.FAILED] == 0
    assert model.resolved_dest_at(0) == "left4dead2/addons/example.bsp"
    assert model.column_key(0) == "entries.th.key"


def test_sort_role_is_typed(tr) -> None:
    model = build_model(
        tr,
        [
            make_entry(1, "maps/B.bsp", size=None),
            make_entry(2, "maps/a.bsp", size=10, status=EntryStatus.UPLOADED),
        ],
    )
    assert model.data(index(model, 0, int(Column.KEY)), SortRole) == "maps/b.bsp"
    assert model.data(index(model, 0, int(Column.SIZE)), SortRole) == -1
    assert model.data(index(model, 1, int(Column.SIZE)), SortRole) == 10
    assert isinstance(model.data(index(model, 0, int(Column.STATUS)), SortRole), int)
    assert model.data(index(model, 0, int(Column.SYNC)), SortRole) == 1


@pytest.mark.parametrize(
    ("size", "expected"),
    [
        (None, "—"),
        (0, "0 B"),
        (999, "999 B"),
        (2048, "2.0 KiB"),
        (13_002_342, "12.4 MiB"),
        (3 * 1024 ** 3, "3.0 GiB"),
    ],
)
def test_format_size(size, expected) -> None:
    assert format_size(size) == expected


def test_invalid_index_returns_none(tr) -> None:
    model = build_model(tr, [])
    from PySide6.QtCore import QModelIndex

    assert model.data(QModelIndex()) is None
    assert model.flags(QModelIndex()) == Qt.ItemFlag.NoItemFlags
