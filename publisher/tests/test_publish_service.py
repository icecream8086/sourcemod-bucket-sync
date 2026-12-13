"""PublishService: deterministic plan, skip cache, batch selection, guard."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import pytest

from bucket_publisher.application.jobs import JobRegistry, UploadState
from bucket_publisher.application.publish_service import PublishService
from bucket_publisher.application.upload_engine import UploadEngine
from bucket_publisher.domain.errors import ConflictError, ValidationFailure
from bucket_publisher.domain.models import (
    ChecksumLevel,
    DriftState,
    EntryStatus,
    MapEntry,
    ObjectRecord,
    ObjectState,
    PlanAction,
)
from bucket_publisher.ports.object_storage import AuthError
from fakes_upload import (
    FakeBus,
    FakeCatalog,
    FakeClock,
    FakeConfigStore,
    FakeObjectStorage,
    make_upload_settings,
)

MIB = 1024 * 1024
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _setup(settings=None):
    catalog = FakeCatalog()
    storage = FakeObjectStorage()
    clock = FakeClock()
    bus = FakeBus()
    config = FakeConfigStore(settings or make_upload_settings())
    engine = UploadEngine(
        storage=storage,
        catalog=catalog,
        clock=clock,
        config=config,
        bus=bus,
        sleep=lambda _seconds: None,
    )
    service = PublishService(
        catalog=catalog,
        config=config,
        clock=clock,
        engine=engine,
        registry=engine.registry,
        bus=bus,
    )
    return service, engine, storage, catalog, bus


def _file(tmp_path, name: str, data: bytes) -> tuple[str, str, int]:
    path = tmp_path / name
    path.write_bytes(data)
    return str(path), hashlib.sha256(data).hexdigest(), len(data)


def _add(
    catalog: FakeCatalog,
    *,
    key: str,
    path: str,
    sha256: str,
    size: int,
    dest: str | None = None,
    sync: bool = True,
    status: EntryStatus = EntryStatus.DRAFT,
) -> MapEntry:
    return catalog.add_entry(
        MapEntry(
            profile_id=1,
            key=key,
            dest=dest,
            sync=sync,
            sha256=sha256,
            size=size,
            local_path=path,
            status=status,
        )
    )


def test_plan_is_deterministic_and_sorted_by_effective_dest_then_key(tmp_path):
    service, _engine, _storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "a.bin", b"aaa")
    _add(
        catalog,
        key="z/file",
        path=path,
        sha256=sha,
        size=size,
        dest="left4dead2/addons/1.bin",
    )
    _add(
        catalog,
        key="a/file",
        path=path,
        sha256=sha,
        size=size,
        dest="left4dead2/addons/2.bin",
    )
    _add(
        catalog,
        key="m/file",
        path=path,
        sha256=sha,
        size=size,
        dest="left4dead2/addons/3.bin",
    )
    first = service.plan(1)
    second = service.plan(1)
    assert first.items == second.items
    assert [(item.dest, item.key) for item in first.items] == sorted(
        (item.dest, item.key) for item in first.items
    )
    assert [item.key for item in first.items] == ["z/file", "a/file", "m/file"]
    assert not first.blocking


def test_batch_selection_only_draft_and_failed(tmp_path):
    service, _engine, _storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "a.bin", b"aaa")
    _add(catalog, key="draft", path=path, sha256=sha, size=size)
    _add(catalog, key="failed", path=path, sha256=sha, size=size, status=EntryStatus.FAILED)
    _add(catalog, key="uploaded", path=path, sha256=sha, size=size, status=EntryStatus.UPLOADED)
    _add(catalog, key="disabled", path=path, sha256=sha, size=size, status=EntryStatus.DISABLED)
    batch = service.batch_entries(1)
    assert {entry.key for entry in batch} == {"draft", "failed"}
    only = service.batch_entries(1, [batch[0].id])
    assert [entry.id for entry in only] == [batch[0].id]


def test_plan_skips_cached_object(tmp_path):
    service, _engine, _storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "a.bin", b"cached")
    catalog.add_entry(
        MapEntry(
            profile_id=1,
            key="k",
            sha256=sha,
            size=size,
            local_path=path,
            status=EntryStatus.DRAFT,
        )
    )
    catalog.write(
        lambda session: session.objects.insert(
            ObjectRecord(
                profile_id=1,
                key="k",
                size=size,
                etag="e",
                checksum_sha256=sha,
                checksum_level=ChecksumLevel.FULL_OBJECT,
                state=ObjectState.UPLOADED,
                drift=DriftState.CLEAN,
            ),
            now=NOW,
        )
    )
    plan = service.plan(1)
    assert plan.items[0].action is PlanAction.SKIP_CACHED
    assert plan.totals["skip_count"] == 1
    assert plan.totals["upload_count"] == 0
    assert not plan.blocking
    result = service.start(1)
    assert result.jobs == ()
    assert _storage.calls == []


def test_plan_does_not_skip_when_drift_is_not_clean(tmp_path):
    service, _engine, _storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "a.bin", b"drift")
    catalog.add_entry(
        MapEntry(profile_id=1, key="k", sha256=sha, size=size, local_path=path)
    )
    catalog.write(
        lambda session: session.objects.insert(
            ObjectRecord(
                profile_id=1,
                key="k",
                size=size,
                checksum_sha256=sha,
                checksum_level=ChecksumLevel.FULL_OBJECT,
                state=ObjectState.UPLOADED,
                drift=DriftState.REMOTE_DRIFT,
            ),
            now=NOW,
        )
    )
    plan = service.plan(1)
    assert plan.items[0].action is PlanAction.UPLOAD


def test_sync_false_is_excluded_without_file_checks(tmp_path):
    service, _engine, _storage, catalog, _bus = _setup()
    catalog.add_entry(
        MapEntry(
            profile_id=1,
            key="imported/never",
            sync=False,
            sha256=None,
            size=None,
            local_path=None,
            origin=__import__(
                "bucket_publisher.domain.models", fromlist=["EntryOrigin"]
            ).EntryOrigin.IMPORT,
        )
    )
    plan = service.plan(1)
    assert plan.items[0].action is PlanAction.EXCLUDED
    assert plan.items[0].reasons == ("sync_disabled",)
    assert plan.totals["excluded_count"] == 1
    assert plan.totals["unknown_size_count"] == 1
    assert plan.totals["total_bytes"] == 0
    assert not plan.issues


def test_missing_local_file_blocks_publish(tmp_path):
    service, _engine, _storage, catalog, _bus = _setup()
    catalog.add_entry(
        MapEntry(
            profile_id=1,
            key="imported/k",
            sha256="a" * 64,
            size=10,
            local_path=None,
            status=EntryStatus.DRAFT,
        )
    )
    plan = service.plan(1)
    assert plan.blocking
    assert any(issue.code == "ENTRY_LOCAL_FILE_MISSING" for issue in plan.issues)
    with pytest.raises(ValidationFailure):
        service.start(1)


def test_zero_byte_file_blocks_publish(tmp_path):
    service, _engine, _storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "empty.bin", b"")
    _add(catalog, key="empty", path=path, sha256=sha, size=size)
    plan = service.plan(1)
    assert plan.blocking
    assert any(issue.code == "UPLOAD_EMPTY_FILE" for issue in plan.issues)


def test_duplicate_effective_dest_blocks_publish(tmp_path):
    service, _engine, _storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "a.bin", b"dup")
    _add(catalog, key="dir/a.bin", path=path, sha256=sha, size=size)
    _add(catalog, key="two", path=path, sha256=sha, size=size, dest="left4dead2/addons/a.bin")
    plan = service.plan(1)
    assert plan.blocking
    codes = [issue.code for issue in plan.issues]
    assert codes.count("DEST_CONFLICT_DUPLICATE") == 2


def test_import_entry_without_size_counts_as_unknown(tmp_path):
    service, _engine, _storage, catalog, _bus = _setup()
    catalog.add_entry(
        MapEntry(
            profile_id=1,
            key="k",
            sha256=None,
            size=None,
            local_path=None,
            status=EntryStatus.DRAFT,
        )
    )
    plan = service.plan(1)
    assert plan.totals["unknown_size_count"] == 1
    assert plan.totals["total_bytes"] == 0
    assert plan.blocking


def test_multipart_item_estimates_class_a(tmp_path):
    service, _engine, _storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "mid.bin", b"x" * (2 * MIB))
    _add(catalog, key="mid", path=path, sha256=sha, size=size)
    plan = service.plan(1)
    item = plan.items[0]
    assert item.parts == 1
    assert item.class_a_estimate == 3
    assert plan.totals["class_a_estimate"] == 3


def test_start_uploads_grouped_key_once_and_marks_all_entries(tmp_path):
    service, _engine, storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "a.bin", b"shared")
    first = _add(catalog, key="shared", path=path, sha256=sha, size=size)
    second = _add(
        catalog,
        key="shared",
        path=path,
        sha256=sha,
        size=size,
        dest="left4dead2/addons/second.bin",
    )
    plan = service.plan(1)
    assert len(plan.items) == 1
    assert set(plan.items[0].entry_ids) == {first.id, second.id}
    result = service.start(1)
    assert len(result.jobs) == 1
    assert result.jobs[0].state is UploadState.COMPLETED
    assert len(storage.calls_for("put_object")) == 1
    statuses = {entry.id: entry.status for entry in catalog.entries()}
    assert statuses == {first.id: EntryStatus.UPLOADED, second.id: EntryStatus.UPLOADED}


def test_start_skips_cached_items_and_only_uploads_missing(tmp_path):
    service, _engine, storage, catalog, _bus = _setup()
    cached_path, cached_sha, cached_size = _file(tmp_path, "cached.bin", b"cached")
    new_path, new_sha, new_size = _file(tmp_path, "new.bin", b"new")
    _add(catalog, key="a/cached", path=cached_path, sha256=cached_sha, size=cached_size)
    _add(catalog, key="b/new", path=new_path, sha256=new_sha, size=new_size)
    catalog.write(
        lambda session: session.objects.insert(
            ObjectRecord(
                profile_id=1,
                key="a/cached",
                size=cached_size,
                checksum_sha256=cached_sha,
                checksum_level=ChecksumLevel.FULL_OBJECT,
                state=ObjectState.UPLOADED,
                drift=DriftState.CLEAN,
            ),
            now=NOW,
        )
    )
    result = service.start(1)
    assert [job.key for job in result.jobs] == ["b/new"]
    assert [call.key for call in storage.calls_for("put_object")] == ["b/new"]


def test_start_rejects_key_with_running_job(tmp_path):
    service, engine, _storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "a.bin", b"busy")
    entry = _add(catalog, key="busy", path=path, sha256=sha, size=size)
    running = engine.plan(path, profile_id=1, key="busy", entry_ids=(entry.id,))
    engine.registry.begin(running)
    try:
        with pytest.raises(ConflictError) as excinfo:
            service.start(1)
        assert excinfo.value.code == "UPLOAD_IN_PROGRESS"
    finally:
        engine.registry.end(running)


def test_auth_failure_stops_the_batch(tmp_path):
    service, _engine, storage, catalog, _bus = _setup()
    first_path, first_sha, first_size = _file(tmp_path, "a.bin", b"one")
    second_path, second_sha, second_size = _file(tmp_path, "b.bin", b"two")
    _add(catalog, key="a/first", path=first_path, sha256=first_sha, size=first_size)
    second = _add(catalog, key="b/second", path=second_path, sha256=second_sha, size=second_size)
    storage.fail_put = [AuthError("bad credentials")]
    result = service.start(1)
    assert len(result.jobs) == 1
    assert result.jobs[0].state is UploadState.FAILED
    assert result.jobs[0].error is not None
    assert result.jobs[0].error.code == "CRED_INVALID"
    assert storage.calls_for("put_object")[0].key == "a/first"
    assert catalog.entries()[1].status is EntryStatus.DRAFT
    assert second.status is EntryStatus.DRAFT


def test_plans_with_blocking_issues_never_touch_storage(tmp_path):
    service, _engine, storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "empty.bin", b"")
    _add(catalog, key="empty", path=path, sha256=sha, size=size)
    with pytest.raises(ValidationFailure):
        service.start(1)
    assert storage.calls == []


def test_failed_job_leaves_breakpoint_and_entry_failed(tmp_path):
    service, engine, storage, catalog, _bus = _setup()
    path, sha, size = _file(tmp_path, "a.bin", b"failing")
    entry = _add(catalog, key="failing", path=path, sha256=sha, size=size)
    storage.fail_put = [AuthError("nope")]
    result = service.start(1)
    assert result.failed
    assert catalog.entries()[0].status is EntryStatus.FAILED
    assert result.jobs[0].state is UploadState.FAILED

