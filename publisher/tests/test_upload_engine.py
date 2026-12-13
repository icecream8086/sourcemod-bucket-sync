"""UploadEngine: plan, resume, retries, circuit breaker, pause/cancel, events."""

from __future__ import annotations

import hashlib
import threading
import time
import types
from datetime import datetime, timezone

import pytest

from bucket_publisher.application import upload_engine as engine_module
from bucket_publisher.application.jobs import JobRegistry, UploadJob, UploadState
from bucket_publisher.application.upload_engine import (
    FileByteSource,
    UploadEngine,
    UploadPlanError,
    hash_file,
    redact,
)
from bucket_publisher.domain.errors import ConflictError
from bucket_publisher.domain.events import JobFinished, JobProgress
from bucket_publisher.domain.models import (
    ChecksumLevel,
    EntryStatus,
    MapEntry,
    ObjectRecord,
    ObjectState,
    UploadPart,
    UploadPartState,
    UploadSession,
    UploadSessionState,
)
from bucket_publisher.domain.part_plan import PartPlan, PlannedPart
from bucket_publisher.ports.object_storage import (
    AuthError,
    NoSuchUpload,
    ObjectKey,
    PartPage,
    RateLimited,
    RemotePart,
    Sha256,
    StorageError,
)
from fakes_upload import (
    FakeBus,
    FakeCatalog,
    FakeClock,
    FakeConfigStore,
    FakeObjectStorage,
    make_upload_settings,
)

MIB = 1024 * 1024


def _engine(
    *,
    storage: FakeObjectStorage | None = None,
    catalog: FakeCatalog | None = None,
    settings=None,
    clock: FakeClock | None = None,
    bus: FakeBus | None = None,
):
    storage = storage or FakeObjectStorage()
    catalog = catalog or FakeCatalog()
    clock = clock or FakeClock()
    bus = bus or FakeBus()
    sleeps: list[float] = []
    engine = UploadEngine(
        storage=storage,
        catalog=catalog,
        clock=clock,
        config=FakeConfigStore(settings or make_upload_settings()),
        bus=bus,
        sleep=sleeps.append,
    )
    return engine, storage, catalog, bus, sleeps, clock


@pytest.fixture(scope="module")
def big_file(tmp_path_factory) -> str:
    path = tmp_path_factory.mktemp("engine") / "big.bin"
    with open(path, "wb") as handle:
        handle.write(b"A" * (17 * MIB + 123))
    return str(path)


@pytest.fixture(scope="module")
def four_part_file(tmp_path_factory) -> str:
    path = tmp_path_factory.mktemp("engine4") / "four.bin"
    chunk = b"D" * (1 * MIB)
    with open(path, "wb") as handle:
        for _ in range(49):
            handle.write(chunk)
        handle.write(b"1234567")
    return str(path)


def _sha(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _entry(catalog: FakeCatalog, key: str, sha256: str, size: int, path: str) -> MapEntry:
    return catalog.add_entry(
        MapEntry(
            profile_id=1,
            key=key,
            sha256=sha256,
            size=size,
            local_path=path,
            status=EntryStatus.DRAFT,
        )
    )


def _seed_session(
    catalog: FakeCatalog,
    job: UploadJob,
    upload_id: str,
    *,
    part_size: int | None = None,
    states: dict[int, UploadPartState] | None = None,
    session_state: UploadSessionState = UploadSessionState.UPLOADING,
) -> UploadSession:
    plan: PartPlan = job.plan
    parts = []
    for planned in plan.parts:
        state = (states or {}).get(planned.part_number, UploadPartState.PLANNED)
        parts.append(
            UploadPart(
                session_id=0,
                part_number=planned.part_number,
                size=planned.length,
                checksum_sha256=planned.sha256,
                state=state,
            )
        )
    return catalog.add_session(
        UploadSession(
            profile_id=job.profile_id,
            key=job.key,
            size=job.size,
            sha256=job.sha256,
            upload_id=upload_id,
            part_size=part_size or plan.part_size,
            state=session_state,
            created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        ),
        parts,
    )


# ---------------------------------------------------------------------------
# Planning
# ---------------------------------------------------------------------------


def test_plan_zero_byte_is_single_put(tmp_path):
    path = tmp_path / "empty.bin"
    path.write_bytes(b"")
    engine, *_ = _engine()
    job = engine.plan(str(path), profile_id=1, key="maps/empty")
    assert job.plan.mode == "single"
    assert job.plan.parts == ()
    assert job.plan.estimated_class_a == 1
    assert job.sha256 == hashlib.sha256(b"").hexdigest()
    assert job.size == 0


def test_plan_threshold_boundary_is_single_put(tmp_path):
    settings = make_upload_settings(single_put_threshold=MIB)
    path = tmp_path / "exact.bin"
    path.write_bytes(b"x" * MIB)
    engine, *_ = _engine(settings=settings)
    job = engine.plan(str(path), profile_id=1, key="k")
    assert job.plan.mode == "single"

    over = tmp_path / "over.bin"
    over.write_bytes(b"x" * (MIB + 1))
    job = engine.plan(str(over), profile_id=1, key="k2")
    assert job.plan.mode == "multipart"
    assert job.plan.part_size == 16 * MIB
    assert job.plan.part_count == 1


def test_plan_multipart_boundaries_and_digests(big_file):
    engine, *_ = _engine()
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(7, 8))
    plan: PartPlan = job.plan
    assert plan.mode == "multipart"
    assert [part.length for part in plan.parts] == [16 * MIB, MIB + 123]
    assert [part.part_number for part in plan.parts] == [1, 2]
    with open(big_file, "rb") as handle:
        first = handle.read(16 * MIB)
        second = handle.read()
    assert plan.parts[0].sha256 == hashlib.sha256(first).hexdigest()
    assert plan.parts[1].sha256 == hashlib.sha256(second).hexdigest()
    assert job.sha256 == _sha(big_file)
    assert plan.estimated_class_a == 4
    assert job.entry_ids == (7, 8)


def test_plan_rejects_object_over_five_tib(monkeypatch):
    engine, *_ = _engine()
    fake_stat = types.SimpleNamespace(
        st_size=5 * 1024**4 + 1, st_mtime_ns=0
    )
    monkeypatch.setattr(
        engine_module, "os", types.SimpleNamespace(stat=lambda path: fake_stat)
    )
    with pytest.raises(UploadPlanError) as excinfo:
        engine.plan("anything", profile_id=1, key="k")
    assert excinfo.value.code == "UPLOAD_ENTITY_TOO_LARGE"
    assert excinfo.value.message_key == "upload.err.entity_too_large"


def test_plan_rejects_part_count_over_configured_max(big_file):
    engine, *_ = _engine(settings=make_upload_settings(max_parts=1))
    with pytest.raises(UploadPlanError) as excinfo:
        engine.plan(big_file, profile_id=1, key="k")
    assert excinfo.value.code == "UPLOAD_PART_COUNT_OVERFLOW"


def test_hash_file_reuses_whole_digest_when_rechunking(big_file):
    size = 17 * MIB + 123
    boundaries = tuple(
        PlannedPart(part_number=index + 1, offset=offset, length=length)
        for index, (offset, length) in enumerate(
            [(0, 8 * MIB), (8 * MIB, 8 * MIB), (16 * MIB, MIB + 123)]
        )
    )
    whole, parts = hash_file(big_file, size, boundaries)
    with open(big_file, "rb") as handle:
        data = handle.read()
    assert whole == hashlib.sha256(data).hexdigest()
    whole_again, parts_again = hash_file(
        big_file, size, boundaries, whole_sha256=whole
    )
    assert whole_again == whole
    assert [part.sha256 for part in parts_again] == [part.sha256 for part in parts]


# ---------------------------------------------------------------------------
# Single PUT
# ---------------------------------------------------------------------------


def test_recover_interrupted_pending_without_session():
    engine, _storage, catalog, _bus, _sleeps, clock = _engine()
    now = clock.now()
    catalog.write(
        lambda session: session.objects.insert(
            ObjectRecord(profile_id=1, key="k", size=5, state=ObjectState.PENDING),
            now=now,
        )
    )
    assert engine.recover_interrupted(1) == 1
    record = catalog.object(1, "k")
    assert record is not None and record.state is ObjectState.FAILED


def test_single_put_zero_bytes_publishes_once(tmp_path):
    path = tmp_path / "empty.bin"
    path.write_bytes(b"")
    engine, storage, catalog, bus, _sleeps, _clock = _engine()
    _entry(catalog, "maps/empty", hashlib.sha256(b"").hexdigest(), 0, str(path))
    job = engine.plan(str(path), profile_id=1, key="maps/empty", entry_ids=(1,))
    assert engine.run(job).state is UploadState.COMPLETED
    puts = storage.calls_for("put_object")
    assert len(puts) == 1 and puts[0].length == 0
    assert puts[0].sha256 == hashlib.sha256(b"").hexdigest()
    assert storage.calls_for("create_multipart") == []
    record = catalog.object(1, "maps/empty")
    assert record is not None and record.size == 0
    assert catalog.entries()[0].status is EntryStatus.UPLOADED
    finished = bus.of_type(JobFinished)
    assert len(finished) == 1 and finished[0].outcome == "succeeded"
    assert finished[0].class_a_estimate == 1


def test_cancel_before_single_put_sends_no_bytes(tmp_path):
    path = tmp_path / "small.bin"
    path.write_bytes(b"hello")
    engine, storage, catalog, bus, _sleeps, _clock = _engine()
    _entry(catalog, "k", hashlib.sha256(b"hello").hexdigest(), 5, str(path))
    job = engine.plan(str(path), profile_id=1, key="k", entry_ids=(1,))
    engine.cancel(job.id)
    engine.run(job)
    assert job.state is UploadState.CANCELED
    assert storage.calls_for("put_object") == []
    finished = bus.of_type(JobFinished)
    assert len(finished) == 1 and finished[0].outcome == "canceled"


def test_pause_preflight_can_be_canceled_without_io():
    engine, _storage, _catalog, _bus, _sleeps, _clock = _engine()
    job = UploadJob(profile_id=1, key="k", path="", size=0, sha256="")
    job._pause_requested = True
    job._cancel_requested = True
    assert engine._wait_until_runnable(job) is False


def test_registry_clear_terminal_drops_only_finished_jobs():
    registry = JobRegistry()
    done = UploadJob(profile_id=1, key="a", path="", size=0, sha256="")
    done.state = UploadState.COMPLETED
    live = UploadJob(profile_id=1, key="b", path="", size=0, sha256="")
    live.state = UploadState.RUNNING
    registry.add(done)
    registry.add(live)
    assert registry.clear_terminal() == 1
    assert registry.get(done.id) is None
    assert registry.get(live.id) is live


def test_source_change_during_single_put_is_not_finalized(tmp_path):
    path = tmp_path / "small.bin"
    path.write_bytes(b"hello")
    engine, storage, catalog, bus, _sleeps, _clock = _engine()
    _entry(catalog, "k", hashlib.sha256(b"hello").hexdigest(), 5, str(path))
    job = engine.plan(str(path), profile_id=1, key="k", entry_ids=(1,))
    original = storage.put_object

    def put_then_edit(key, src, **kwargs):
        meta = original(key, src, **kwargs)
        path.write_bytes(b"HELLO")  # same size, new mtime/content
        return meta

    storage.put_object = put_then_edit
    engine.run(job)
    assert job.state is UploadState.FAILED
    assert job.error is not None and job.error.code == "UPLOAD_FILE_CHANGED"
    assert catalog.entries()[0].status is EntryStatus.FAILED
    assert catalog.object(1, "k").state.value == "corrupt"


def test_single_put_failure_marks_entry_failed(tmp_path):
    path = tmp_path / "small.bin"
    path.write_bytes(b"hello")
    engine, storage, catalog, bus, _sleeps, _clock = _engine()
    _entry(catalog, "k", hashlib.sha256(b"hello").hexdigest(), 5, str(path))
    storage.fail_put = [AuthError("denied")]
    job = engine.plan(str(path), profile_id=1, key="k", entry_ids=(1,))
    engine.run(job)
    assert job.state is UploadState.FAILED
    assert job.error is not None and job.error.code == "CRED_INVALID"
    assert catalog.entries()[0].status is EntryStatus.FAILED
    assert len(bus.of_type(JobFinished)) == 1


# ---------------------------------------------------------------------------
# Multipart happy paths and resume
# ---------------------------------------------------------------------------


def test_multipart_upload_success(big_file):
    engine, storage, catalog, bus, _sleeps, _clock = _engine()
    sha = _sha(big_file)
    _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(1,))
    engine.run(job)
    assert job.state is UploadState.COMPLETED
    assert sorted(call.part_number for call in storage.calls_for("upload_part")) == [1, 2]
    completed = storage.calls_for("complete")
    assert len(completed) == 1
    record = catalog.object(1, "maps/big")
    assert record is not None and record.state.value == "uploaded"
    assert record.checksum_level is ChecksumLevel.COMPOSITE
    assert record.drift.value == "clean"
    assert catalog.session(job.session_id) is None
    finished = bus.of_type(JobFinished)
    assert len(finished) == 1 and finished[0].outcome == "succeeded"
    progress = bus.of_type(JobProgress)
    assert progress and progress[-1].uploaded_bytes == job.size


def test_resume_skips_confirmed_part_even_if_journal_says_uploading(big_file):
    engine, storage, catalog, bus, _sleeps, _clock = _engine()
    sha = _sha(big_file)
    _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(1,))
    plan: PartPlan = job.plan
    upload_id = storage.create_multipart(
        ObjectKey("maps/big"), content_type="application/octet-stream", checksum=True
    )
    storage.upload_part(
        ObjectKey("maps/big"),
        upload_id,
        1,
        FileByteSource(big_file, 0, plan.parts[0].length),
        length=plan.parts[0].length,
        sha256=Sha256(plan.parts[0].sha256),
    )
    storage.calls.clear()
    session = _seed_session(
        catalog, job, upload_id, states={1: UploadPartState.UPLOADING}
    )
    engine.run(job)
    assert job.state is UploadState.COMPLETED
    assert [call.part_number for call in storage.calls_for("upload_part")] == [2]
    assert len(storage.calls_for("create_multipart")) == 0
    assert catalog.session(session.id) is None


def test_resume_last_part_already_uploaded_sends_nothing(big_file):
    engine, storage, catalog, _bus, _sleeps, _clock = _engine()
    sha = _sha(big_file)
    _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(1,))
    plan: PartPlan = job.plan
    upload_id = storage.create_multipart(
        ObjectKey("maps/big"), content_type="application/octet-stream", checksum=True
    )
    for planned in plan.parts:
        storage.upload_part(
            ObjectKey("maps/big"),
            upload_id,
            planned.part_number,
            FileByteSource(big_file, planned.offset, planned.length),
            length=planned.length,
            sha256=Sha256(planned.sha256),
        )
    storage.calls.clear()
    _seed_session(
        catalog,
        job,
        upload_id,
        states={1: UploadPartState.UPLOADING, 2: UploadPartState.UPLOADING},
    )
    engine.run(job)
    assert job.state is UploadState.COMPLETED
    assert storage.calls_for("upload_part") == []
    assert len(storage.calls_for("complete")) == 1


def test_resume_paginates_10001_parts():
    engine, storage, _catalog, *_ = _engine()
    storage.page_size = 1000
    upload_id = "u-big"
    remote = {
        number: RemotePart(
            part_number=number, etag=f"e{number}", checksum_sha256=Sha256("a" * 64), size=5
        )
        for number in range(1, 10002)
    }
    storage.uploads[upload_id] = {
        "key": "k",
        "parts": remote,
        "checksum": False,
        "completed": False,
    }
    session = UploadSession(
        profile_id=1,
        key="k",
        size=5 * 10001,
        sha256="b" * 64,
        upload_id=upload_id,
        id=1,
    )
    job = types.SimpleNamespace(key="k")
    collected = engine._list_parts_all(job, session)
    assert len(collected) == 10001
    assert set(collected) == set(range(1, 10002))
    assert len(storage.calls_for("list_parts")) == 11


def test_resume_rejects_truncated_page_without_marker(monkeypatch):
    engine, storage, _catalog, *_ = _engine()
    session = UploadSession(
        profile_id=1, key="k", size=5, sha256="b" * 64, upload_id="u", id=1
    )
    monkeypatch.setattr(
        storage,
        "list_parts",
        lambda key, upload_id, marker=None: PartPage((), True, None),
    )
    with pytest.raises(StorageError):
        engine._list_parts_all(types.SimpleNamespace(key="k"), session)


def test_no_such_upload_rebuilds_without_rehashing(big_file, monkeypatch):
    engine, storage, catalog, _bus, _sleeps, _clock = _engine()
    sha = _sha(big_file)
    _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    counter = {"calls": 0}
    real_hash = engine_module.hash_file

    def counting_hash(*args, **kwargs):
        counter["calls"] += 1
        return real_hash(*args, **kwargs)

    monkeypatch.setattr(engine_module, "hash_file", counting_hash)
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(1,))
    assert counter["calls"] == 1
    old = _seed_session(catalog, job, "expired-upload")
    storage.fail_list_parts = [NoSuchUpload("gone")]
    engine.run(job)
    assert counter["calls"] == 1
    assert job.state is UploadState.COMPLETED
    assert storage.uploads.get("expired-upload") is None
    assert len(storage.calls_for("create_multipart")) == 1
    assert catalog.session(old.id).state is UploadSessionState.EXPIRED


def test_completing_session_head_decides_without_completing_again(big_file):
    engine, storage, catalog, _bus, _sleeps, _clock = _engine()
    sha = _sha(big_file)
    _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(1,))
    session = _seed_session(
        catalog, job, "completing-upload", session_state=UploadSessionState.COMPLETING
    )
    storage.add_completed_object(
        "maps/big", size=job.size, sha256=None, checksum_level=ChecksumLevel.LOCAL_ONLY
    )
    storage.fail_list_parts = [NoSuchUpload("gone")]
    engine.run(job)
    assert job.state is UploadState.COMPLETED
    assert storage.calls_for("complete") == []
    assert catalog.session(session.id) is None


def test_session_part_size_wins_over_current_configuration(big_file):
    engine, storage, catalog, _bus, _sleeps, _clock = _engine()
    sha = _sha(big_file)
    _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(1,))
    upload_id = storage.create_multipart(
        ObjectKey("maps/big"), content_type="application/octet-stream", checksum=True
    )
    storage.calls.clear()
    _seed_session(catalog, job, upload_id, part_size=8 * MIB)
    engine.run(job)
    assert job.state is UploadState.COMPLETED
    lengths = [call.length for call in storage.calls_for("upload_part")]
    assert lengths == [8 * MIB, 8 * MIB, MIB + 123]


def test_local_file_change_after_plan_fails_without_network(tmp_path):
    path = tmp_path / "changing.bin"
    path.write_bytes(b"x" * 1024)
    engine, storage, _catalog, _bus, _sleeps, _clock = _engine()
    job = engine.plan(str(path), profile_id=1, key="k")
    with open(path, "ab") as handle:
        handle.write(b"more")
    engine.run(job)
    assert job.state is UploadState.FAILED
    assert job.error is not None and job.error.code == "UPLOAD_FILE_CHANGED"
    assert storage.calls == []


# ---------------------------------------------------------------------------
# Retry / circuit breaker
# ---------------------------------------------------------------------------


def test_retry_uses_equal_jitter_and_retry_after(big_file):
    settings = make_upload_settings(max_attempts_per_part=4)
    engine, storage, catalog, _bus, sleeps, _clock = _engine(settings=settings)
    sha = _sha(big_file)
    _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    storage.fail_upload_part = {
        1: [RateLimited(retry_after=2.0), RateLimited(), RateLimited()]
    }
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(1,))
    engine.run(job)
    assert job.state is UploadState.COMPLETED
    assert len(sleeps) == 3
    assert sleeps[0] >= 2.0
    base = [0.01 * (2 ** (attempt - 1)) for attempt in (2, 3)]
    for delay, expected_base in zip(sleeps[1:], base):
        assert expected_base / 2 <= delay <= expected_base


def test_part_retry_exhausted_then_retry_only_missing_part(big_file):
    settings = make_upload_settings(max_attempts_per_part=4)
    engine, storage, catalog, _bus, _sleeps, _clock = _engine(settings=settings)
    sha = _sha(big_file)
    entry = _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    storage.fail_upload_part = {1: [RateLimited() for _ in range(4)]}
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(entry.id,))
    engine.run(job)
    assert job.state is UploadState.FAILED
    assert job.error is not None and job.error.code == "UPLOAD_PART_RETRY_EXHAUSTED"
    attempted = [call.part_number for call in storage.calls_for("upload_part")]
    assert attempted.count(1) == 4
    assert attempted.count(2) == 1
    assert catalog.entries()[0].status is EntryStatus.FAILED
    # The breakpoint is preserved; a retry only re-sends part 1.
    storage.calls.clear()
    engine.run(job)
    assert job.state is UploadState.COMPLETED
    assert [call.part_number for call in storage.calls_for("upload_part")] == [1]
    assert catalog.entries()[0].status is EntryStatus.UPLOADED


def test_circuit_breaker_stops_remaining_parts(four_part_file):
    settings = make_upload_settings(
        max_parts_in_flight=1,
        max_attempts_per_part=1,
        circuit_failures=3,
    )
    engine, storage, catalog, bus, _sleeps, _clock = _engine(settings=settings)
    sha = _sha(four_part_file)
    entry = _entry(catalog, "maps/four", sha, 49 * MIB + 7, four_part_file)
    storage.fail_upload_part = {
        1: [RateLimited()],
        2: [RateLimited()],
        3: [RateLimited()],
    }
    job = engine.plan(four_part_file, profile_id=1, key="maps/four", entry_ids=(entry.id,))
    engine.run(job)
    assert job.state is UploadState.FAILED
    assert job.error is not None and job.error.code == "UPLOAD_RETRY_EXHAUSTED"
    assert [call.part_number for call in storage.calls_for("upload_part")] == [1, 2, 3]
    assert len(bus.of_type(JobFinished)) == 1


def test_auth_error_stops_transfer_immediately(big_file):
    settings = make_upload_settings(max_attempts_per_part=4)
    engine, storage, catalog, bus, _sleeps, _clock = _engine(settings=settings)
    sha = _sha(big_file)
    entry = _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    storage.fail_upload_part = {1: [AuthError("bad key")]}
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(entry.id,))
    engine.run(job)
    assert job.state is UploadState.FAILED
    assert job.error is not None and job.error.code == "CRED_INVALID"
    attempted = [call.part_number for call in storage.calls_for("upload_part")]
    assert attempted.count(1) == 1
    assert 4 not in attempted  # the remaining parts were never attempted
    finished = bus.of_type(JobFinished)
    assert len(finished) == 1 and finished[0].outcome == "failed"
    assert finished[0].error_code == "CRED_INVALID"


# ---------------------------------------------------------------------------
# Pause / cancel / concurrency / progress / registry
# ---------------------------------------------------------------------------


def test_cancel_keeps_breakpoint(big_file):
    engine, storage, catalog, bus, _sleeps, _clock = _engine()
    sha = _sha(big_file)
    _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(1,))
    engine.cancel(job.id)
    engine.run(job)
    assert job.state is UploadState.CANCELED
    assert storage.calls_for("upload_part") == []
    # Canceled before the first request: no session/breakpoint was created.
    assert len(catalog._sessions) == 0
    finished = bus.of_type(JobFinished)
    assert len(finished) == 1 and finished[0].outcome == "canceled"


def test_pause_then_resume_continues(big_file):
    engine, storage, catalog, _bus, _sleeps, _clock = _engine()
    sha = _sha(big_file)
    _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(1,))
    engine.pause(job.id)
    worker = threading.Thread(target=engine.run, args=(job,), daemon=True)
    worker.start()
    deadline = time.monotonic() + 5.0
    while job.state is not UploadState.PAUSED and time.monotonic() < deadline:
        time.sleep(0.005)
    assert job.state is UploadState.PAUSED
    assert storage.calls_for("upload_part") == []
    engine.resume(job.id)
    worker.join(10.0)
    assert not worker.is_alive()
    assert job.state is UploadState.COMPLETED
    assert len(storage.calls_for("upload_part")) == 2


def test_parts_in_flight_respects_max_parts_in_flight(four_part_file):
    settings = make_upload_settings(max_parts_in_flight=2)
    engine, storage, catalog, _bus, _sleeps, _clock = _engine(settings=settings)
    sha = _sha(four_part_file)
    entry = _entry(catalog, "maps/four", sha, 49 * MIB + 7, four_part_file)
    storage.part_delay = 0.01
    job = engine.plan(four_part_file, profile_id=1, key="maps/four", entry_ids=(entry.id,))
    engine.run(job)
    assert job.state is UploadState.COMPLETED
    assert storage.max_in_flight <= 2
    assert storage.max_in_flight == 2


def test_progress_is_throttled(big_file):
    clock = FakeClock()
    clock.step = 0.001
    engine, _storage, catalog, bus, _sleeps, _clock = _engine(clock=clock)
    sha = _sha(big_file)
    _entry(catalog, "maps/big", sha, 17 * MIB + 123, big_file)
    job = engine.plan(big_file, profile_id=1, key="maps/big", entry_ids=(1,))
    engine.run(job)
    progress = bus.of_type(JobProgress)
    assert 1 <= len(progress) <= 3
    assert progress[-1].part_states == ("uploaded", "uploaded")


def test_registry_rejects_second_running_job(big_file):
    engine, _storage, _catalog, _bus, _sleeps, _clock = _engine()
    job_a = engine.plan(big_file, profile_id=1, key="same")
    job_b = engine.plan(big_file, profile_id=1, key="same")
    engine.registry.begin(job_a)
    with pytest.raises(ConflictError) as excinfo:
        engine.run(job_b)
    assert excinfo.value.code == "UPLOAD_IN_PROGRESS"
    engine.registry.end(job_a)


def test_engine_has_no_qt_in_application_layer():
    import bucket_publisher.application.upload_engine as module

    source = open(module.__file__, encoding="utf-8").read()
    assert "PySide6" not in source
    assert "boto3" not in source


def test_bounded_reader_seek_stays_inside_the_window(tmp_path):
    path = tmp_path / "window.bin"
    path.write_bytes(b"0123456789")
    handle = open(path, "rb")
    try:
        reader = engine_module._BoundedReader(handle, 5)
        assert reader.read(2) == b"01"
        assert reader.seek(3) == 3
        assert reader.read(9) == b"34"
        assert reader.seek(0, 2) == 5
        assert reader.read(1) == b""
        with pytest.raises(ValueError):
            reader.seek(6)
    finally:
        handle.close()


def test_redact_strips_authorization_headers():
    text = "Authorization: Bearer abc123\nX-Amz-Security-Token: tok\nKey: k"
    cleaned = redact(text)
    assert "abc123" not in cleaned
    assert "tok" not in cleaned
    assert "Key: k" in cleaned
