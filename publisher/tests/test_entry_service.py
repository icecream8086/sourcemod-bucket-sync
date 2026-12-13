"""``EntryService`` use cases: validation, revision, sync, probe/attach, clear."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from bucket_publisher.application.entry_service import (
    ClearReport,
    EntryService,
    FileProbe,
)
from bucket_publisher.domain.errors import (
    RevisionConflict,
    StorageError,
    ValidationFailure,
)
from bucket_publisher.domain.events import EntryChanged
from bucket_publisher.domain.models import (
    DriftState,
    EntryOrigin,
    EntryStatus,
    ObjectRecord,
    ObjectState,
    UploadSession,
)
from fakes import FakeClock, FakeEventBus, InMemoryCatalog

NOW = datetime(2026, 3, 4, 5, 6, 7, 8000, tzinfo=timezone.utc)
SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64


@pytest.fixture()
def env() -> SimpleNamespace:
    clock = FakeClock(NOW)
    catalog = InMemoryCatalog(now=clock.now)
    bus = FakeEventBus()
    service = EntryService(catalog, bus, clock)
    profile = catalog.add_profile()
    catalog.writes = 0
    catalog.write_attempts = 0
    return SimpleNamespace(
        clock=clock,
        catalog=catalog,
        bus=bus,
        service=service,
        profile=profile,
        pid=int(profile.id),
    )


def _uploaded(env: SimpleNamespace, entry, *, needs_reexport: bool = False):
    return env.catalog.write(
        lambda session: session.entries.update(
            replace(
                entry,
                status=EntryStatus.UPLOADED,
                needs_reexport=needs_reexport,
            ),
            now=NOW,
        )
    )


# --------------------------------------------------------------------------- #
# create
# --------------------------------------------------------------------------- #
def test_create_entry_stores_dest_only_when_explicit(env: SimpleNamespace) -> None:
    entry = env.service.create_entry(env.pid, "maps/a.vpk")

    assert entry.dest is None
    assert entry.sync is True
    assert entry.origin is EntryOrigin.MANUAL
    assert entry.status is EntryStatus.DRAFT
    assert entry.revision == 1
    assert entry.needs_reexport is True
    assert entry.id is not None
    effective, issues = env.service.preview_dest(entry.key, entry.dest)
    assert effective == "left4dead2/addons/a.vpk"
    assert issues == ()


def test_create_entry_trims_explicit_dest_and_normalizes_sha(
    env: SimpleNamespace,
) -> None:
    entry = env.service.create_entry(
        env.pid,
        "maps/b.vpk",
        dest="  left4dead2/custom/b.vpk  ",
        sha256="A" * 64,
    )

    assert entry.dest == "left4dead2/custom/b.vpk"
    assert entry.sha256 == SHA_A
    effective, _ = env.service.preview_dest(entry.key, entry.dest)
    assert effective == "left4dead2/custom/b.vpk"


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"key": ""}, "KEY_EMPTY"),
        ({"key": "http://example.com/a.vpk"}, "KEY_URL_SCHEME"),
        ({"key": "maps/a.vpk", "dest": "../escape.vpk"}, "DEST_ROOT_ESCAPE"),
        ({"key": "maps/a.vpk", "sha256": "not-a-sha"}, "SHA256_INVALID_FORMAT"),
    ],
)
def test_create_entry_rejects_field_errors(
    env: SimpleNamespace, kwargs: dict, code: str
) -> None:
    key = kwargs.pop("key")
    with pytest.raises(ValidationFailure) as caught:
        env.service.create_entry(env.pid, key, **kwargs)

    assert code in {issue.code for issue in caught.value.issues}
    assert env.catalog.writes == 0
    assert env.bus.events == []


def test_create_entry_publishes_after_commit(env: SimpleNamespace) -> None:
    published: list[EntryChanged] = []
    original = env.bus.publish

    def publish(event: object) -> None:
        # A read session must already see the committed row.
        assert env.catalog.entry_rows(env.pid)
        assert isinstance(event, EntryChanged)
        published.append(event)
        original(event)

    env.bus.publish = publish
    entry = env.service.create_entry(env.pid, "maps/a.vpk")

    assert len(published) == 1
    assert published[0].entry_id == entry.id
    assert published[0].profile_id == env.pid
    assert published[0].change == "created"
    assert published[0].revision == 1
    assert "key" in published[0].fields


def test_create_entry_missing_profile_raises_store_not_found(
    env: SimpleNamespace,
) -> None:
    with pytest.raises(StorageError) as caught:
        env.service.create_entry(999, "maps/a.vpk")
    assert caught.value.code == "STORE_NOT_FOUND"
    assert env.catalog.entries == {}


# --------------------------------------------------------------------------- #
# update / revision
# --------------------------------------------------------------------------- #
def test_update_entry_bumps_revision_and_publishes(env: SimpleNamespace) -> None:
    entry = env.service.create_entry(env.pid, "maps/a.vpk")
    env.bus.clear()

    updated = env.service.update_entry(entry.id, dest="left4dead2/x.vpk")

    assert updated.dest == "left4dead2/x.vpk"
    assert updated.revision == 2
    event = env.bus.of_type(EntryChanged)[-1]
    assert event.change == "updated"
    assert event.revision == 2
    assert "dest" in event.fields
    # UNSET keeps fields untouched.
    renamed = env.service.update_entry(updated.id, key="maps/b.vpk")
    assert renamed.dest == "left4dead2/x.vpk"
    assert renamed.revision == 3


def test_update_entry_revision_conflict(env: SimpleNamespace) -> None:
    entry = env.service.create_entry(env.pid, "maps/a.vpk")

    with pytest.raises(RevisionConflict) as caught:
        env.service.update_entry(
            entry.id, dest="left4dead2/x.vpk", expected_revision=99
        )

    assert caught.value.expected == 99
    assert caught.value.actual == 1
    assert caught.value.code == "ENTRY_REVISION_CONFLICT"
    assert env.catalog.entries[int(entry.id)].dest is None

    service_view = env.service.update_entry(entry.id, dest="left4dead2/x.vpk")
    assert service_view.revision == 2
    with pytest.raises(RevisionConflict):
        # The stale object still carries revision 1.
        env.service.update_entry(entry.id, dest="left4dead2/y.vpk", expected_revision=1)


def test_update_entry_missing_raises_store_not_found(env: SimpleNamespace) -> None:
    with pytest.raises(StorageError) as caught:
        env.service.update_entry(999, dest="left4dead2/x.vpk")
    assert caught.value.code == "STORE_NOT_FOUND"


def test_content_change_demotes_uploaded_to_draft(env: SimpleNamespace) -> None:
    entry = env.service.create_entry(env.pid, "maps/a.vpk", sha256=SHA_A)
    uploaded = _uploaded(env, entry)
    assert uploaded.status is EntryStatus.UPLOADED
    env.bus.clear()

    updated = env.service.update_entry(uploaded.id, key="maps/b.vpk")

    assert updated.status is EntryStatus.DRAFT
    assert updated.needs_reexport is True
    assert updated.revision == uploaded.revision + 1
    event = env.bus.of_type(EntryChanged)[-1]
    assert event.change == "status"
    assert "status" in event.fields
    assert "needs_reexport" in event.fields


def test_local_path_only_change_does_not_require_reexport(
    env: SimpleNamespace,
) -> None:
    entry = env.service.create_entry(
        env.pid, "maps/a.vpk", sha256=SHA_A, local_path="/src/a.vpk", size=10
    )
    uploaded = _uploaded(env, entry, needs_reexport=False)

    updated = env.service.update_entry(uploaded.id, local_path="/src/elsewhere.vpk")

    assert updated.local_path == "/src/elsewhere.vpk"
    assert updated.status is EntryStatus.UPLOADED
    assert updated.needs_reexport is False


def test_update_entry_clears_dest_with_none(env: SimpleNamespace) -> None:
    entry = env.service.create_entry(
        env.pid, "maps/a.vpk", dest="left4dead2/custom/a.vpk"
    )
    cleared = env.service.update_entry(entry.id, dest=None)
    assert cleared.dest is None


# --------------------------------------------------------------------------- #
# set_sync
# --------------------------------------------------------------------------- #
def test_set_sync_disables_then_reenables_without_evidence(
    env: SimpleNamespace,
) -> None:
    entry = env.service.create_entry(env.pid, "maps/a.vpk")
    disabled = env.service.set_sync(entry.id, False)

    assert disabled.sync is False
    assert disabled.status is EntryStatus.DISABLED
    assert disabled.revision == 2
    assert env.bus.of_type(EntryChanged)[-1].change == "status"

    # Idempotent re-delivery: no write, no event.
    env.catalog.writes = 0
    env.bus.clear()
    same = env.service.set_sync(disabled.id, False)
    assert same.revision == disabled.revision
    assert env.catalog.writes == 0
    assert env.bus.events == []

    enabled = env.service.set_sync(disabled.id, True)
    assert enabled.sync is True
    assert enabled.status is EntryStatus.DRAFT
    assert enabled.revision == 3


def test_set_sync_reenables_to_uploaded_when_objects_evidence_matches(
    env: SimpleNamespace,
) -> None:
    entry = env.service.create_entry(
        env.pid,
        "maps/a.vpk",
        sha256=SHA_A,
        size=1024,
        local_path="/src/a.vpk",
        origin=EntryOrigin.IMPORT,
    )
    env.catalog.write(
        lambda session: session.objects.insert(
            ObjectRecord(
                profile_id=env.pid,
                key=entry.key,
                size=1024,
                checksum_sha256=SHA_A,
                state=ObjectState.UPLOADED,
                drift=DriftState.CLEAN,
            ),
            now=NOW,
        )
    )
    disabled = env.service.set_sync(entry.id, False)
    assert disabled.status is EntryStatus.DISABLED

    enabled = env.service.set_sync(disabled.id, True)

    assert enabled.status is EntryStatus.UPLOADED
    assert enabled.needs_reexport is True


def test_set_sync_evidence_rejects_size_mismatch(env: SimpleNamespace) -> None:
    entry = env.service.create_entry(
        env.pid, "maps/a.vpk", sha256=SHA_A, size=1024, local_path="/src/a.vpk"
    )
    env.catalog.write(
        lambda session: session.objects.insert(
            ObjectRecord(
                profile_id=env.pid,
                key=entry.key,
                size=2048,
                checksum_sha256=SHA_A,
                state=ObjectState.UPLOADED,
                drift=DriftState.CLEAN,
            ),
            now=NOW,
        )
    )
    disabled = env.service.set_sync(entry.id, False)
    enabled = env.service.set_sync(disabled.id, True)
    assert enabled.status is EntryStatus.DRAFT


# --------------------------------------------------------------------------- #
# delete
# --------------------------------------------------------------------------- #
def test_delete_entry_removes_row_and_publishes(env: SimpleNamespace) -> None:
    entry = env.service.create_entry(env.pid, "maps/a.vpk")
    env.bus.clear()

    deleted = env.service.delete_entry(entry.id)

    assert deleted.id == entry.id
    assert env.catalog.entry_rows(env.pid) == []
    event = env.bus.of_type(EntryChanged)[-1]
    assert event.change == "deleted"
    assert event.entry_id == entry.id
    with pytest.raises(StorageError):
        env.service.require_entry(entry.id)


# --------------------------------------------------------------------------- #
# probe_file / attach_local_file
# --------------------------------------------------------------------------- #
def test_probe_file_streams_and_hashes(tmp_path) -> None:
    clock = FakeClock(NOW)
    service = EntryService(InMemoryCatalog(now=clock.now), FakeEventBus(), clock)
    payload = b"vpk-bytes" * (300_000)  # > one 1 MiB chunk
    target = tmp_path / "c1m1_hotel.vpk"
    target.write_bytes(payload)

    probe = service.probe_file(str(target))

    assert isinstance(probe, FileProbe)
    assert probe.size == len(payload)
    assert probe.sha256 == hashlib.sha256(payload).hexdigest()
    size, sha = probe  # the documented (size, sha256) tuple shape
    assert (size, sha) == (probe.size, probe.sha256)


def test_probe_file_missing_reports_basename_only(tmp_path) -> None:
    clock = FakeClock(NOW)
    service = EntryService(InMemoryCatalog(now=clock.now), FakeEventBus(), clock)

    with pytest.raises(StorageError) as caught:
        service.probe_file(str(tmp_path / "gone.vpk"))

    assert caught.value.code == "STORE_READ"
    assert caught.value.path == "gone.vpk"


def test_attach_local_file_binds_and_keeps_draft(env: SimpleNamespace, tmp_path) -> None:
    imported = env.catalog.add_entry(
        env.pid,
        "maps/imported.vpk",
        origin=EntryOrigin.IMPORT,
        status=EntryStatus.DRAFT,
        sha256=None,
        local_path=None,
        size=None,
    )
    payload = b"imported-content"
    target = tmp_path / "imported.vpk"
    target.write_bytes(payload)
    env.bus.clear()

    attached = env.service.attach_local_file(imported.id, str(target))

    assert attached.origin is EntryOrigin.IMPORT
    assert attached.status is EntryStatus.DRAFT
    assert attached.local_path == str(target)
    assert attached.size == len(payload)
    assert attached.sha256 == hashlib.sha256(payload).hexdigest()
    event = env.bus.of_type(EntryChanged)[-1]
    assert event.change == "updated"
    assert {"local_path", "size", "sha256"} <= set(event.fields)


def test_attach_local_file_same_content_keeps_needs_reexport_false(
    env: SimpleNamespace, tmp_path
) -> None:
    target = tmp_path / "same.vpk"
    target.write_bytes(b"same")
    sha = hashlib.sha256(b"same").hexdigest()
    entry = env.catalog.add_entry(
        env.pid,
        "maps/same.vpk",
        origin=EntryOrigin.IMPORT,
        sha256=sha,
        size=4,
        local_path="/old/same.vpk",
        needs_reexport=False,
    )

    attached = env.service.attach_local_file(entry.id, str(target))

    assert attached.needs_reexport is False

    target.write_bytes(b"changed-content")
    changed = env.service.attach_local_file(attached.id, str(target))
    assert changed.needs_reexport is True
    assert changed.sha256 == hashlib.sha256(b"changed-content").hexdigest()


def test_attach_local_file_accepts_measured_values(
    env: SimpleNamespace, tmp_path
) -> None:
    target = tmp_path / "x.vpk"
    target.write_bytes(b"x")
    entry = env.catalog.add_entry(
        env.pid, "maps/x.vpk", origin=EntryOrigin.IMPORT, sha256=None
    )

    attached = env.service.attach_local_file(
        entry.id, str(target), size=1234, sha256=SHA_B
    )

    assert attached.size == 1234
    assert attached.sha256 == SHA_B


def test_attach_local_file_positional_contract(env: SimpleNamespace) -> None:
    """``attach_local_file(entry_id, path, size, sha256)`` is callable positionally."""
    entry = env.catalog.add_entry(
        env.pid, "maps/pos.vpk", origin=EntryOrigin.IMPORT, sha256=None
    )

    attached = env.service.attach_local_file(entry.id, "/src/pos.vpk", 42, SHA_B)

    assert attached.size == 42
    assert attached.sha256 == SHA_B
    assert attached.local_path == "/src/pos.vpk"


def test_attach_local_file_rejects_invalid_sha(env: SimpleNamespace) -> None:
    entry = env.catalog.add_entry(
        env.pid, "maps/bad.vpk", origin=EntryOrigin.IMPORT, sha256=None
    )

    with pytest.raises(ValidationFailure) as caught:
        env.service.attach_local_file(entry.id, "/src/bad.vpk", 7, "not-a-sha")

    assert "SHA256_INVALID_FORMAT" in {issue.code for issue in caught.value.issues}
    assert env.catalog.entries[int(entry.id)].sha256 is None


# --------------------------------------------------------------------------- #
# suggest_key (DOMAIN §4.0)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("C:\\src\\maps\\c1m1_hotel.vpk", "maps/c1m1_hotel"),
        ("/src/a.b.vpk", "maps/a.b"),
        ("/src/materials/x/y.vmt", "materials/y"),
        ("/src/custom.txt", "addons/custom"),
        ("/src/noext", "addons/noext"),
        ("/src/.vpk", ""),
    ],
)
def test_suggest_key_rules(
    env: SimpleNamespace, path: str, expected: str
) -> None:
    assert env.service.suggest_key(env.pid, path) == expected


def test_suggest_key_appends_suffix_on_collision(env: SimpleNamespace) -> None:
    env.service.create_entry(env.pid, "maps/c1m1_hotel")
    env.service.create_entry(env.pid, "maps/c1m1_hotel-2")

    assert env.service.suggest_key(env.pid, "/src/c1m1_hotel.vpk") == (
        "maps/c1m1_hotel-3"
    )


# --------------------------------------------------------------------------- #
# clear_workspace / counts
# --------------------------------------------------------------------------- #
def test_clear_workspace_deletes_entries_and_sessions_only_for_profile(
    env: SimpleNamespace,
) -> None:
    other = env.catalog.add_profile(name="other", bucket="bucket-b")
    first = env.service.create_entry(env.pid, "maps/a.vpk")
    second = env.service.create_entry(env.pid, "maps/b.vpk")
    survivor = env.service.create_entry(int(other.id), "maps/c.vpk")
    env.catalog.write(
        lambda session: session.uploads.insert(
            UploadSession(
                profile_id=env.pid,
                key="maps/a.vpk",
                size=10,
                sha256=SHA_A,
                upload_id="upload-1",
            ),
            now=NOW,
        )
    )
    env.bus.clear()

    report = env.service.clear_workspace(env.pid)

    assert isinstance(report, ClearReport)
    assert report.entries == 2
    assert report.sessions == 1
    assert env.catalog.entry_rows(env.pid) == []
    assert env.catalog.sessions == {}
    assert [row.id for row in env.catalog.entry_rows(int(other.id))] == [survivor.id]
    deleted = [event for event in env.bus.of_type(EntryChanged) if event.change == "deleted"]
    assert {event.entry_id for event in deleted} == {first.id, second.id}


def test_counts_and_list_filters(env: SimpleNamespace) -> None:
    env.service.create_entry(env.pid, "maps/a.vpk")
    second = env.service.create_entry(env.pid, "maps/b.vpk", sync=False)

    counts = env.service.counts(env.pid)
    assert counts[EntryStatus.DRAFT] == 2

    assert [row.id for row in env.service.list_entries(env.pid, sync=False)] == [
        second.id
    ]
    assert env.service.get_entry(second.id) == second
