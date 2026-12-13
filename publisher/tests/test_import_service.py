"""``ImportService`` use cases: all-or-nothing syntax, per-entry skips, one write."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from bucket_publisher.application.import_service import (
    IMPORT_DEST_NORMALIZED,
    ImportReport,
    ImportService,
)
from bucket_publisher.domain.errors import StorageError
from bucket_publisher.domain.events import EntryChanged
from bucket_publisher.domain.models import (
    EntryOrigin,
    EntryStatus,
    MapEntry,
    Severity,
)
from fakes import FakeClock, FakeEventBus, FakeSyncMapGateway, InMemoryCatalog

NOW = datetime(2026, 3, 4, 5, 6, 7, 8000, tzinfo=timezone.utc)
SHA_A = "a" * 64
SHA_B = "b" * 64

GOOD_MAP = (
    "# imported by hand\n"
    "\n"
    "[[files]]\n"
    'key = "maps/a.vpk"\n'
    'dest = "left4dead2/custom/a.vpk"\n'
    'sha256 = "' + ("A" * 64) + '"\n'
    "\n"
    "[[files]]\n"
    'key = "maps/b.vpk"\n'
    "sync = false\n"
    "\n"
    "[[files]]\n"
    'key = "http://example.com/c.vpk"\n'
    "\n"
    "[[files]]\n"
    'key = "maps/d.vpk"\n'
    "future_field = 1\n"
)


@pytest.fixture()
def env() -> SimpleNamespace:
    clock = FakeClock(NOW)
    catalog = InMemoryCatalog(now=clock.now)
    bus = FakeEventBus()
    gateway = FakeSyncMapGateway()
    service = ImportService(catalog, bus, clock, gateway)
    profile = catalog.add_profile()
    catalog.writes = 0
    catalog.write_attempts = 0
    return SimpleNamespace(
        clock=clock,
        catalog=catalog,
        bus=bus,
        gateway=gateway,
        service=service,
        profile=profile,
        pid=int(profile.id),
    )


def test_import_inserts_valid_entries_and_skips_invalid(env: SimpleNamespace) -> None:
    env.gateway.files["in.toml"] = GOOD_MAP.encode("utf-8")

    report = env.service.import_sync_map(env.pid, "in.toml")

    assert isinstance(report, ImportReport)
    assert report.imported == 3
    assert report.skipped == 1
    assert report.aborted is False
    codes = [issue.code for issue in report.issues]
    assert "IMPORT_ENTRY_SKIPPED" in codes
    assert "IMPORT_UNKNOWN_FIELD" in codes

    rows = {row.key: row for row in env.catalog.entry_rows(env.pid)}
    assert set(rows) == {"maps/a.vpk", "maps/b.vpk", "maps/d.vpk"}
    first = rows["maps/a.vpk"]
    assert first.dest == "left4dead2/custom/a.vpk"
    assert first.sha256 == SHA_A  # normalized to lowercase
    assert first.origin is EntryOrigin.IMPORT
    assert first.status is EntryStatus.DRAFT
    assert first.local_path is None
    assert first.size is None
    assert first.needs_reexport is True
    assert rows["maps/b.vpk"].sync is False
    # §5.2: no objects row is written by an import.
    assert env.catalog.objects == {}
    # One write transaction for the whole import.
    assert env.catalog.write_attempts == 1
    assert env.catalog.writes == 1
    created = env.bus.of_type(EntryChanged)
    assert len(created) == 3
    assert {event.change for event in created} == {"created"}
    assert report.entry_ids == tuple(
        int(row.id) for row in env.catalog.entry_rows(env.pid)
    )


def test_syntax_error_applies_nothing(env: SimpleNamespace) -> None:
    existing = env.catalog.add_entry(env.pid, "maps/kept.vpk")
    env.gateway.files["bad.toml"] = (
        b'[[files]]\nkey = "maps/a.vpk"\ndest = \n'
    )

    report = env.service.import_sync_map(env.pid, "bad.toml")

    assert report.imported == 0
    assert report.skipped == 0
    assert report.aborted is True
    syntax = [issue for issue in report.issues if issue.code == "IMPORT_SYNTAX_ERROR"]
    assert len(syntax) == 1
    assert syntax[0].severity is Severity.ERROR
    assert isinstance(syntax[0].params["line"], int)
    assert isinstance(syntax[0].params["column"], int)
    assert syntax[0].params["line"] >= 1
    assert env.catalog.entry_rows(env.pid) == [existing]
    # No write transaction was even attempted.
    assert env.catalog.write_attempts == 1  # only the seed above
    assert env.bus.events == []


def test_import_without_files_table_is_aborted(env: SimpleNamespace) -> None:
    env.gateway.files["empty.toml"] = b"# nothing here\n"

    report = env.service.import_sync_map(env.pid, "empty.toml")

    assert report.imported == 0
    assert report.aborted is True
    assert "IMPORT_MISSING_FILES" in {issue.code for issue in report.issues}
    assert env.catalog.entries == {}
    assert env.catalog.write_attempts == 0


def test_import_read_error_propagates(env: SimpleNamespace) -> None:
    with pytest.raises(StorageError) as caught:
        env.service.import_sync_map(env.pid, "missing.toml")
    assert caught.value.code == "STORE_READ"


def test_import_never_overwrites_existing_key_rows(env: SimpleNamespace) -> None:
    original = env.catalog.add_entry(
        env.pid,
        "maps/a.vpk",
        sha256=SHA_B,
        status=EntryStatus.UPLOADED,
        needs_reexport=False,
    )
    env.gateway.files["in.toml"] = (
        b'[[files]]\nkey = "maps/a.vpk"\n'
    )

    report = env.service.import_sync_map(env.pid, "in.toml")

    assert report.imported == 1
    rows = env.catalog.entry_rows(env.pid)
    assert len(rows) == 2
    kept = env.catalog.entries[int(original.id)]
    assert kept == original  # untouched: same status/revision/sha
    imported = [row for row in rows if row.id != original.id][0]
    assert imported.origin is EntryOrigin.IMPORT
    assert imported.status is EntryStatus.DRAFT


def test_import_notes_dest_equal_to_default_as_info(env: SimpleNamespace) -> None:
    env.gateway.files["in.toml"] = (
        b'[[files]]\nkey = "maps/a.vpk"\ndest = "left4dead2/addons/"\n'
    )

    report = env.service.import_sync_map(env.pid, "in.toml")

    assert report.imported == 1
    assert report.normalized == 1
    note = [issue for issue in report.issues if issue.code == IMPORT_DEST_NORMALIZED]
    assert len(note) == 1
    assert note[0].severity is Severity.INFO
    # The raw text is stored; the export render is what canonicalizes it (§5.1).
    row = env.catalog.entry_rows(env.pid)[0]
    assert row.dest == "left4dead2/addons/"


def test_import_preserves_missing_sha_and_empty_dir(env: SimpleNamespace) -> None:
    env.gateway.files["in.toml"] = (
        b"[[files]]\n"
        b'key = "maps/a.vpk"\n'
        b"\n"
        b"[[files]]\n"
        b'key = "maps/b.vpk"\n'
        b'sha256 = "' + SHA_B.encode() + b'"\n'
    )

    env.service.import_sync_map(env.pid, "in.toml")

    rows = {row.key: row for row in env.catalog.entry_rows(env.pid)}
    assert rows["maps/a.vpk"].sha256 is None
    assert rows["maps/b.vpk"].sha256 == SHA_B


def test_import_missing_profile_raises_and_writes_nothing(
    env: SimpleNamespace,
) -> None:
    env.gateway.files["in.toml"] = b'[[files]]\nkey = "maps/a.vpk"\n'

    with pytest.raises(StorageError) as caught:
        env.service.import_sync_map(999, "in.toml")

    assert caught.value.code == "STORE_NOT_FOUND"
    assert env.catalog.entries == {}
    assert env.catalog.writes == 0


def test_import_bytes_helper_and_parse_and_import_alias(
    env: SimpleNamespace,
) -> None:
    report = env.service.import_bytes(
        env.pid, '[[files]]\nkey = "maps/a.vpk"\n', path="<memory>"
    )
    assert report.imported == 1
    assert report.path == "<memory>"
    assert len(report.entry_ids) == 1

    env.gateway.files["in.toml"] = b'[[files]]\nkey = "maps/b.vpk"\n'
    alias_report = env.service.parse_and_import(env.pid, "in.toml")
    assert alias_report.imported == 1
    assert len(env.catalog.entry_rows(env.pid)) == 2


def test_imported_rows_share_one_transaction_and_roll_back_on_failure(
    env: SimpleNamespace,
) -> None:
    env.catalog.fail_entry_insert_after = 1  # type: ignore[attr-defined]
    env.gateway.files["in.toml"] = (
        b'[[files]]\nkey = "maps/a.vpk"\n\n[[files]]\nkey = "maps/b.vpk"\n'
    )

    with pytest.raises(StorageError):
        env.service.import_sync_map(env.pid, "in.toml")

    # All-or-nothing at the transaction boundary, even for a mid-way failure.
    assert env.catalog.entry_rows(env.pid) == []
    assert env.catalog.write_attempts == 1
    assert env.catalog.writes == 0
