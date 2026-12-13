"""Repository behaviour on a real SQLite workspace through the ORM.

Covers the v2 ``ports.catalog`` contract: optimistic update/delete on every
mutable entity (profile, capability snapshot, entry, object, upload session,
upload part), ``delete_many`` rollback, ``mark_reexported`` version bumps,
append-only inserts, FK cascades, resumable-session uniqueness and the
datetime/enum/bool boundary conversions.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, select

from bucket_publisher.domain.errors import RevisionConflict, StorageError
from bucket_publisher.domain.models import (
    BucketProfile,
    ChecksumLevel,
    DriftState,
    EntryOrigin,
    EntryStatus,
    MapEntry,
    ObjectRecord,
    ObjectState,
    ProfileCapability,
    UploadPart,
    UploadPartState,
    UploadSession,
    UploadSessionState,
)
from bucket_publisher.infrastructure.catalog import (
    ProfileCapabilityDegradedRow,
    SqliteCatalog,
    UploadPartRow,
    new_session,
    to_ms,
)
from bucket_publisher.infrastructure.catalog.orm import EntryRow, ObjectRow, UploadSessionRow

NOW = datetime(2026, 3, 4, 5, 6, 7, 8000, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=5)
SHA = "a" * 64
SHA_B = "b" * 64
PART_SIZE = 16 * 1024 * 1024


@pytest.fixture()
def store(tmp_path: Path) -> SqliteCatalog:
    catalog = SqliteCatalog(tmp_path / "workspace.sqlite")
    yield catalog
    catalog.close()


def make_profile(
    store: SqliteCatalog, *, name: str = "main", bucket: str = "bucket-a"
) -> BucketProfile:
    return store.write(
        lambda session: session.profiles.insert(
            BucketProfile(
                name=name,
                endpoint="http://127.0.0.1:9000",
                region="us-east-1",
                bucket=bucket,
            ),
            now=NOW,
        )
    )


def make_entry(store: SqliteCatalog, profile: BucketProfile, **overrides) -> MapEntry:
    key = overrides.pop("key", "maps/a.vpk")
    entry = MapEntry(profile_id=int(profile.id), key=key, **overrides)
    return store.write(lambda session: session.entries.insert(entry, now=NOW))


def make_session(
    store: SqliteCatalog, profile: BucketProfile, *, upload_id: str = "upload-1"
) -> UploadSession:
    session = UploadSession(
        profile_id=int(profile.id),
        key="maps/a.vpk",
        size=32 * 1024 * 1024,
        sha256=SHA,
        upload_id=upload_id,
        part_size=PART_SIZE,
    )
    return store.write(
        lambda store_session: store_session.uploads.insert(session, now=NOW)
    )


def count_rows(store: SqliteCatalog, model) -> int:
    with new_session(store.reader_engine) as session:
        return int(session.scalar(select(func.count()).select_from(model)) or 0)


# --------------------------------------------------------------------------- #
# profiles
# --------------------------------------------------------------------------- #
def test_profile_crud_and_optimistic_locking(store: SqliteCatalog) -> None:
    profile = make_profile(store)
    assert profile.id == 1
    assert profile.revision == 1
    assert to_ms(profile.created_at) == to_ms(NOW)

    with store.read() as session:
        assert session.profiles.get(profile.id) == profile
        assert session.profiles.list() == [profile]
        assert (
            session.profiles.find_identity(
                profile.endpoint, profile.bucket, profile.region, True
            )
            == profile
        )
        assert (
            session.profiles.find_identity(
                profile.endpoint, profile.bucket, profile.region, False
            )
            is None
        )

    with pytest.raises(StorageError) as caught:
        make_profile(store)
    assert caught.value.code == "STORE_CONFLICT"

    updated = store.write(
        lambda session: session.profiles.update(
            replace(profile, name="renamed"), now=LATER
        )
    )
    assert updated.name == "renamed"
    assert updated.revision == 2
    assert to_ms(updated.created_at) == to_ms(NOW)
    assert to_ms(updated.updated_at) == to_ms(LATER)

    with pytest.raises(RevisionConflict) as stale_update:
        store.write(
            lambda session: session.profiles.update(
                replace(profile, name="too-late"), now=LATER
            )
        )
    assert stale_update.value.expected == 1
    assert stale_update.value.actual == 2

    with pytest.raises(RevisionConflict):
        store.write(lambda session: session.profiles.delete(profile.id, expected_revision=1))

    store.write(lambda session: session.profiles.delete(profile.id, expected_revision=2))
    with store.read() as session:
        assert session.profiles.get(profile.id) is None

    with pytest.raises(StorageError) as caught_missing:
        store.write(lambda session: session.profiles.delete(999, expected_revision=1))
    assert caught_missing.value.code == "STORE_NOT_FOUND"


def test_profile_delete_cascades_every_child_row(store: SqliteCatalog) -> None:
    profile = make_profile(store)
    pid = int(profile.id)
    session_row = make_session(store, profile)
    make_entry(store, profile)

    capability = store.write(
        lambda session: session.capabilities.replace(
            ProfileCapability(
                profile_id=pid,
                probed_at=NOW,
                s3_standard=True,
                sha256_single_put=True,
                sha256_multipart_part=True,
                multipart=True,
                degraded_codes=("PROBE_PARTIAL",),
            ),
            expected_revision=None,
        )
    )
    assert capability.revision == 1
    store.write(
        lambda session: session.objects.insert(
            ObjectRecord(
                profile_id=pid,
                key="maps/a.vpk",
                size=1024,
                etag="etag-1",
                checksum_level=ChecksumLevel.NONE,
                last_seen_at=NOW,
                state=ObjectState.UPLOADED,
                drift=DriftState.CLEAN,
            ),
            now=NOW,
        )
    )
    store.write(
        lambda session: session.upload_parts.insert_many(
            [
                UploadPart(
                    session_id=int(session_row.id),
                    part_number=1,
                    size=PART_SIZE,
                    etag="",
                    state=UploadPartState.PLANNED,
                ),
                UploadPart(
                    session_id=int(session_row.id),
                    part_number=2,
                    size=PART_SIZE,
                    etag="e2",
                    state=UploadPartState.UPLOADED,
                ),
            ],
            now=NOW,
        )
    )

    store.write(
        lambda session: session.profiles.delete(
            pid, expected_revision=profile.revision
        )
    )

    assert count_rows(store, EntryRow) == 0
    assert count_rows(store, ObjectRow) == 0
    assert count_rows(store, UploadSessionRow) == 0
    assert count_rows(store, UploadPartRow) == 0
    assert count_rows(store, ProfileCapabilityDegradedRow) == 0
    with store.read() as session:
        assert session.capabilities.get(pid) is None
        assert session.entries.list(pid) == []
        assert session.objects.list(pid) == []
        assert session.uploads.list_active(pid) == []


# --------------------------------------------------------------------------- #
# capabilities
# --------------------------------------------------------------------------- #
def test_capability_replace_is_optimistic_and_drops_stale_codes(
    store: SqliteCatalog,
) -> None:
    profile = make_profile(store)
    pid = int(profile.id)

    def snapshot(
        codes: tuple[str, ...], version: int, single_put: bool = False
    ) -> ProfileCapability:
        return ProfileCapability(
            profile_id=pid,
            probed_at=NOW,
            s3_standard=True,
            sha256_single_put=single_put,
            sha256_multipart_part=True,
            multipart=True,
            probe_version=version,
            degraded_codes=codes,
        )

    first = store.write(
        lambda session: session.capabilities.replace(
            snapshot(("PROBE_PARTIAL", "CHECKSUM_SINGLE_PUT_UNSUPPORTED"), 1),
            expected_revision=None,
        )
    )
    assert first.revision == 1
    assert first.degraded_codes == (
        "CHECKSUM_SINGLE_PUT_UNSUPPORTED",
        "PROBE_PARTIAL",
    )

    second = store.write(
        lambda session: session.capabilities.replace(
            snapshot(("PROBE_UNAVAILABLE",), 2, single_put=True),
            expected_revision=first.revision,
        )
    )
    assert second.revision == 2
    assert second.degraded_codes == ("PROBE_UNAVAILABLE",)
    assert second.sha256_single_put is True

    with pytest.raises(RevisionConflict) as stale:
        store.write(
            lambda session: session.capabilities.replace(
                snapshot(("PROBE_PARTIAL",), 3), expected_revision=1
            )
        )
    assert stale.value.expected == 1
    assert stale.value.actual == 2

    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.capabilities.replace(
                snapshot(("PROBE_PARTIAL",), 3), expected_revision=None
            )
        )

    other = make_profile(store, name="other", bucket="bucket-b")
    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.capabilities.replace(
                ProfileCapability(
                    profile_id=int(other.id),
                    probed_at=NOW,
                    s3_standard=True,
                    sha256_single_put=True,
                    sha256_multipart_part=True,
                    multipart=True,
                ),
                expected_revision=5,
            )
        )

    third = store.write(
        lambda session: session.capabilities.replace(
            snapshot((), 4), expected_revision=second.revision
        )
    )
    assert third.revision == 3
    assert third.degraded_codes == ()
    with store.read() as session:
        current = session.capabilities.get(pid)
    assert current is not None
    assert current.revision == 3
    assert current.probe_version == 4


# --------------------------------------------------------------------------- #
# entries
# --------------------------------------------------------------------------- #
def test_entry_crud_counts_search_and_mark_reexported(store: SqliteCatalog) -> None:
    profile = make_profile(store)
    pid = int(profile.id)
    manual = make_entry(store, profile)
    imported = make_entry(
        store,
        profile,
        key="maps/other.vpk",
        dest="left4dead2/addons/renamed.vpk",
        sync=False,
        sha256=SHA_B,
        local_path="C:/src/maps/other.vpk",
        size=2048,
        origin=EntryOrigin.IMPORT,
    )
    duplicate_key = make_entry(store, profile, key="maps/a.vpk")
    assert {manual.id, imported.id, duplicate_key.id} == {1, 2, 3}

    with store.read() as session:
        assert len(session.entries.list(pid)) == 3
        assert len(session.entries.find_by_key(pid, "maps/a.vpk")) == 2
        assert [
            entry.id
            for entry in session.entries.list(pid, status=EntryStatus.DRAFT)
        ] == [1, 2, 3]
        assert [
            entry.id for entry in session.entries.list(pid, sync=False)
        ] == [2]
        assert [
            entry.id for entry in session.entries.list(pid, search="renamed")
        ] == [2]
        assert [
            entry.id for entry in session.entries.list(pid, search="maps/a")
        ] == [1, 3]
        assert len(session.entries.list(pid, limit=2, offset=1)) == 2
        counts = session.entries.counts(pid)
    assert counts[EntryStatus.DRAFT] == 3
    assert counts[EntryStatus.UPLOADED] == 0
    assert counts[EntryStatus.FAILED] == 0
    assert counts[EntryStatus.DISABLED] == 0

    uploaded = store.write(
        lambda session: session.entries.update(
            replace(imported, status=EntryStatus.UPLOADED), now=LATER
        )
    )
    assert uploaded.revision == 2
    assert uploaded.status is EntryStatus.UPLOADED
    assert to_ms(uploaded.updated_at) == to_ms(LATER)

    stale = [manual, uploaded]
    zeroed = store.write(
        lambda session: session.entries.mark_reexported(stale, now=LATER)
    )
    assert [entry.revision for entry in zeroed] == [2, 3]
    assert all(entry.needs_reexport is False for entry in zeroed)

    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.entries.mark_reexported([manual], now=LATER)
        )

    with store.read() as session:
        assert session.entries.get(1).revision == 2
        assert session.entries.get(2).revision == 3
        assert session.entries.get(3).needs_reexport is True

    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.entries.delete(1, expected_revision=1)
        )
    store.write(lambda session: session.entries.delete(3, expected_revision=1))
    with store.read() as session:
        assert session.entries.get(3) is None
        assert len(session.entries.list(pid)) == 2

    with store.read() as session:
        remaining = list(session.entries.list(pid))
    assert len(remaining) == 2
    store.write(lambda session: session.entries.delete_many(remaining))
    with store.read() as session:
        assert session.entries.list(pid) == []


def test_delete_many_rolls_back_on_one_stale_revision(store: SqliteCatalog) -> None:
    profile = make_profile(store)
    pid = int(profile.id)
    first = make_entry(store, profile, key="maps/one.vpk")
    second = make_entry(store, profile, key="maps/two.vpk")

    updated_first = store.write(
        lambda session: session.entries.update(
            replace(first, size=10), now=LATER
        )
    )
    assert updated_first.revision == 2

    # The second item is fresh (revision 1) but the first one is stale: the
    # whole transaction must roll back, so both rows survive.
    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.entries.delete_many(
                [second, replace(first, revision=1)]
            )
        )
    with store.read() as session:
        assert len(session.entries.list(pid)) == 2
        assert session.entries.get(second.id).revision == 1

    store.write(
        lambda session: session.entries.delete_many([second, updated_first])
    )
    with store.read() as session:
        assert session.entries.list(pid) == []


def test_entry_value_round_trip_types(store: SqliteCatalog) -> None:
    profile = make_profile(store)
    entry = make_entry(
        store,
        profile,
        key="maps/stripped.vpk",
        dest=None,
        sync=False,
        sha256=None,
        local_path=None,
        size=0,
        origin=EntryOrigin.IMPORT,
        status=EntryStatus.DISABLED,
        needs_reexport=False,
    )
    with store.read() as session:
        loaded = session.entries.get(int(entry.id))
    assert loaded is not None
    assert loaded.key == "maps/stripped.vpk"
    assert loaded.dest is None
    assert loaded.sync is False
    assert loaded.sha256 is None
    assert loaded.local_path is None
    assert loaded.size == 0
    assert loaded.origin is EntryOrigin.IMPORT
    assert loaded.status is EntryStatus.DISABLED
    assert loaded.needs_reexport is False
    assert loaded.revision == 1
    assert to_ms(loaded.created_at) == to_ms(NOW)


def test_entry_check_constraints_raise_storage_error(store: SqliteCatalog) -> None:
    profile = make_profile(store)
    with pytest.raises(StorageError):
        make_entry(store, profile, key="http://example.com/a.vpk")
    with pytest.raises(StorageError):
        make_entry(store, profile, sha256="not-a-sha")


# --------------------------------------------------------------------------- #
# objects
# --------------------------------------------------------------------------- #
def test_object_insert_update_delete_with_optimistic_lock(
    store: SqliteCatalog,
) -> None:
    profile = make_profile(store)
    pid = int(profile.id)
    record = store.write(
        lambda session: session.objects.insert(
            ObjectRecord(
                profile_id=pid,
                key="maps/b.vpk",
                size=1024,
                etag="etag-1",
                checksum_sha256=SHA,
                checksum_level=ChecksumLevel.FULL_OBJECT,
                last_modified=NOW,
                last_seen_at=None,  # adapter clock fills this in
                state=ObjectState.UPLOADED,
                drift=DriftState.CLEAN,
            ),
            now=NOW,
        )
    )
    assert record.revision == 1
    assert record.last_seen_at is not None
    assert to_ms(record.last_modified) == to_ms(NOW)

    with store.read() as session:
        loaded = session.objects.get(pid, "maps/b.vpk")
        assert loaded == record
        assert [item.key for item in session.objects.list(pid)] == ["maps/b.vpk"]

    with pytest.raises(StorageError) as caught:
        store.write(
            lambda session: session.objects.insert(
                replace(record, revision=1), now=NOW
            )
        )
    assert caught.value.code == "STORE_CONFLICT"

    updated = store.write(
        lambda session: session.objects.update(
            replace(record, size=2048, drift=DriftState.REMOTE_DRIFT), now=LATER
        )
    )
    assert updated.revision == 2
    assert updated.size == 2048
    assert updated.drift is DriftState.REMOTE_DRIFT

    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.objects.update(
                replace(record, size=4096), now=LATER
            )
        )
    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.objects.delete(
                pid, "maps/b.vpk", expected_revision=1
            )
        )
    store.write(
        lambda session: session.objects.delete(
            pid, "maps/b.vpk", expected_revision=updated.revision
        )
    )
    with store.read() as session:
        assert session.objects.get(pid, "maps/b.vpk") is None
    with pytest.raises(StorageError) as caught_missing:
        store.write(
            lambda session: session.objects.delete(
                pid, "maps/b.vpk", expected_revision=1
            )
        )
    assert caught_missing.value.code == "STORE_NOT_FOUND"


# --------------------------------------------------------------------------- #
# upload sessions + parts
# --------------------------------------------------------------------------- #
def test_resumable_session_unique_index_and_optimistic_updates(
    store: SqliteCatalog,
) -> None:
    profile = make_profile(store)
    session_row = make_session(store, profile)
    assert session_row.id == 1
    assert session_row.revision == 1
    assert session_row.state is UploadSessionState.PENDING

    with pytest.raises(StorageError) as caught:
        make_session(store, profile, upload_id="upload-2")
    assert caught.value.code == "STORE_CONFLICT"

    with store.read() as session:
        resumable = session.uploads.find_resumable(
            int(profile.id), "maps/a.vpk", SHA
        )
        assert resumable is not None
        assert resumable.id == 1
        assert resumable.part_size == PART_SIZE
        assert len(session.uploads.list_active(int(profile.id))) == 1

    completed = store.write(
        lambda session: session.uploads.update(
            replace(session_row, state=UploadSessionState.COMPLETED), now=LATER
        )
    )
    assert completed.state is UploadSessionState.COMPLETED
    assert completed.revision == 2
    assert to_ms(completed.created_at) == to_ms(NOW)

    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.uploads.update(
                replace(session_row, attempts=3), now=LATER
            )
        )

    with store.read() as session:
        assert session.uploads.find_resumable(int(profile.id), "maps/a.vpk", SHA) is None
        assert session.uploads.list_active(int(profile.id)) == []

    other = UploadSession(
        profile_id=int(profile.id),
        key="maps/a.vpk",
        size=32 * 1024 * 1024,
        sha256=SHA_B,
        upload_id="upload-3",
        part_size=PART_SIZE,
        state=UploadSessionState.UPLOADING,
    )
    inserted = store.write(lambda session: session.uploads.insert(other, now=NOW))
    assert inserted.id == 2
    assert inserted.revision == 1

    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.uploads.delete(2, expected_revision=5)
        )
    store.write(lambda session: session.uploads.delete(2, expected_revision=1))
    with store.read() as session:
        assert session.uploads.get(2) is None


def test_upload_parts_append_update_delete_and_cascade(store: SqliteCatalog) -> None:
    profile = make_profile(store)
    session_row = make_session(store, profile)
    sid = int(session_row.id)
    parts = store.write(
        lambda session: session.upload_parts.insert_many(
            [
                UploadPart(
                    session_id=sid,
                    part_number=1,
                    size=PART_SIZE,
                    etag="",
                    state=UploadPartState.PLANNED,
                ),
                UploadPart(
                    session_id=sid,
                    part_number=2,
                    size=PART_SIZE,
                    etag="e2",
                    state=UploadPartState.UPLOADED,
                ),
            ],
            now=NOW,
        )
    )
    assert [(part.part_number, part.revision) for part in parts] == [(1, 1), (2, 1)]

    with pytest.raises(StorageError):
        store.write(
            lambda session: session.upload_parts.insert_many(
                [
                    UploadPart(
                        session_id=sid,
                        part_number=1,
                        size=PART_SIZE,
                        etag="dup",
                        state=UploadPartState.PLANNED,
                    )
                ],
                now=NOW,
            )
        )

    updated = store.write(
        lambda session: session.upload_parts.update(
            replace(parts[0], etag="etag-1", state=UploadPartState.UPLOADED),
            now=LATER,
        )
    )
    assert updated.revision == 2
    assert updated.etag == "etag-1"
    assert to_ms(updated.updated_at) == to_ms(LATER)

    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.upload_parts.update(
                replace(parts[0], etag="stale"), now=LATER
            )
        )
    with pytest.raises(RevisionConflict):
        store.write(
            lambda session: session.upload_parts.delete(
                sid, 1, expected_revision=1
            )
        )

    store.write(
        lambda session: session.upload_parts.delete(
            sid, 1, expected_revision=updated.revision
        )
    )
    with store.read() as session:
        remaining = session.upload_parts.list(sid)
    assert [part.part_number for part in remaining] == [2]

    # Deleting the session cascades the remaining part at the database level.
    store.write(
        lambda session: session.uploads.delete(
            sid, expected_revision=session_row.revision
        )
    )
    assert count_rows(store, UploadPartRow) == 0


# --------------------------------------------------------------------------- #
# transaction semantics / concurrency
# --------------------------------------------------------------------------- #
def test_write_rolls_back_on_exception_and_stays_usable(store: SqliteCatalog) -> None:
    profile = make_profile(store)
    pid = int(profile.id)

    def boom(session) -> None:
        session.entries.insert(MapEntry(profile_id=pid, key="maps/rolled.vpk"), now=NOW)
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        store.write(boom)
    with store.read() as session:
        assert session.entries.list(pid) == []

    survivor = make_entry(store, profile)
    assert survivor.revision == 1
    with store.read() as session:
        assert len(session.entries.list(pid)) == 1


def test_write_reentrancy_is_refused(store: SqliteCatalog) -> None:
    with pytest.raises(StorageError) as caught:
        store.write(lambda session: store.write(lambda inner: None))
    assert caught.value.code == "STORE_REENTRANT_WRITE"


def test_read_session_cannot_write(store: SqliteCatalog) -> None:
    with store.read() as session:
        with pytest.raises(StorageError):
            session.entries.insert(
                MapEntry(profile_id=1, key="maps/read-only.vpk"), now=NOW
            )


def test_closed_catalog_refuses_reads_and_writes(tmp_path: Path) -> None:
    catalog = SqliteCatalog(tmp_path / "workspace.sqlite")
    catalog.close()
    with pytest.raises(StorageError):
        catalog.write(lambda session: None)
    with pytest.raises(StorageError):
        with catalog.read():
            pass


def test_concurrent_writers_are_serialised(store: SqliteCatalog) -> None:
    errors: list[BaseException] = []
    ids: list[int] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        try:
            profile = store.write(
                lambda session: session.profiles.insert(
                    BucketProfile(
                        name=f"profile-{index}",
                        endpoint="http://127.0.0.1:9000",
                        region="us-east-1",
                        bucket=f"bucket-{index}",
                    ),
                    now=NOW,
                )
            )
            with lock:
                ids.append(int(profile.id))
        except BaseException as exc:  # pragma: no cover - failure reporting
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors, errors
    assert len(ids) == 8
    assert len(set(ids)) == 8
    with store.read() as session:
        assert len(session.profiles.list()) == 8


def test_revisions_are_visible_after_every_write(store: SqliteCatalog) -> None:
    profile = make_profile(store)
    entry = make_entry(store, profile)
    first = store.write(
        lambda session: session.entries.update(
            replace(entry, size=1), now=LATER
        )
    )
    second = store.write(
        lambda session: session.entries.update(
            replace(first, size=2), now=LATER
        )
    )
    assert (entry.revision, first.revision, second.revision) == (1, 2, 3)
    with store.read() as session:
        assert session.entries.get(entry.id).revision == 3


def test_orm_emits_versioned_update_and_delete(store: SqliteCatalog) -> None:
    """``version_id_col`` puts ``revision`` in the WHERE clause (ORM-level lock)."""
    from sqlalchemy import event

    profile = make_profile(store)
    entry = make_entry(store, profile)
    statements: list[str] = []

    @event.listens_for(store.writer_engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    updated = store.write(
        lambda session: session.entries.update(
            replace(entry, size=123), now=LATER
        )
    )
    store.write(
        lambda session: session.entries.delete(
            int(updated.id), expected_revision=updated.revision
        )
    )

    update_sql = next(
        statement for statement in statements if statement.startswith("UPDATE entries")
    )
    delete_sql = next(
        statement for statement in statements if statement.startswith("DELETE FROM entries")
    )
    assert "revision = ?" in update_sql
    assert "revision = ?" in delete_sql
    assert "WHERE" in update_sql and "WHERE" in delete_sql
