"""The upload engine: plan, resume, transfer, verify, retry, pause/cancel.

Pure Python (no Qt, no SDK, no sqlite): the only outbound edges are the
``ObjectStorage`` port, the ``CatalogStore`` port, the injected ``Clock`` and
the ``ProgressSink`` (``EventBus.publish`` in production).  Thresholds come from
``ConfigStore.load().upload`` — never from constants duplicated in this module
(the one table of defaults lives in ``ports/settings.py``).

Behaviour follows UPLOAD-PIPELINE sections 3-9:

* ``plan()`` hashes the file once (128 KiB buffer), producing the whole-file
  SHA-256 and every part digest;
* single PUT at or below ``single_put_threshold`` (including 0 B), multipart
  above it, > 5 TiB rejected;
* resume reconciles against ``ListParts`` (all pages, the remote journal is the
  only truth) while ``upload_parts`` is a cache;
* a part is re-sent only when the remote journal cannot confirm it;
* retry/backoff and circuit breaking come from ``UploadSettings``;
* pause stops scheduling new parts, cancel keeps the durable breakpoint;
* ``JobProgress`` is throttled to ``progress_hz`` and ``JobFinished`` is
  published exactly once per job.
"""

from __future__ import annotations

import dataclasses
import hashlib
import os
import random
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime
from typing import IO, Any, Callable, Sequence

from ..domain.errors import DomainError, ErrorInfo
from ..domain.events import EntryChanged, JobFinished, JobProgress
from ..domain.models import (
    ChecksumLevel,
    DegradedCode,
    DriftState,
    EntryStatus,
    ObjectRecord,
    ObjectState,
    ProfileCapability,
    Severity,
    UploadPart,
    UploadPartState,
    UploadSession,
    UploadSessionState,
)
from ..domain.part_plan import (
    MAX_OBJECT_SIZE,
    MAX_PARTS,
    MIB,
    PartPlan,
    PlannedPart,
    estimated_class_a,
    plan_for_size,
    plan_parts,
)
from ..ports.catalog import CatalogSession, CatalogStore
from ..ports.clock import Clock
from ..ports.events import EventBus, ProgressSink
from ..ports.object_storage import (
    AuthError,
    BucketNotFound,
    ByteSource,
    ChecksumMismatch,
    EntityTooLarge,
    InvalidPart,
    InvalidPartOrder,
    NoSuchUpload,
    ObjectKey,
    ObjectNotFound,
    ObjectStorage,
    PartPage,
    RateLimited,
    RemoteObjectMeta,
    RemotePart,
    Sha256,
    StorageCapabilities,
    StorageError,
    StorageUnavailable,
    TooManyParts,
    UnsupportedCapability,
)
from ..ports.settings import ConfigStore, UploadSettings
from .jobs import JobRegistry, UploadJob, UploadState

HASH_CHUNK = 128 * 1024


class UploadPlanError(DomainError):
    """A file cannot be planned (too large, too many parts, unreadable)."""

    def __init__(
        self,
        code: str,
        message_key: str,
        message: str = "",
        *,
        params: dict[str, str | int] | None = None,
    ) -> None:
        super().__init__(message or code, code=code)
        self.message_key = message_key
        self.params = dict(params or {})


class _EngineFailure(Exception):
    """Internal classified failure; converted to ``JobFinished(failed)``."""

    def __init__(
        self,
        code: str,
        message_key: str,
        message: str = "",
        detail: str | None = None,
    ) -> None:
        super().__init__(message or code)
        self.code = code
        self.message_key = message_key
        self.detail = detail or message or None

    def error_info(self) -> ErrorInfo:
        return ErrorInfo(code=self.code, message_key=self.message_key, detail=self.detail)


class _RebuildSession(Exception):
    """The remote upload id vanished mid-transfer; rebuild and continue."""


def hash_file(
    path: str,
    size: int,
    parts: Sequence[PlannedPart],
    *,
    whole_sha256: str | None = None,
) -> tuple[str, tuple[PlannedPart, ...]]:
    """Read the file once, returning the whole digest and every part digest.

    ``parts`` are the content-independent boundaries from ``domain.part_plan``;
    the domain fills ``sha256`` here so the arithmetic stays pure.
    ``whole_sha256`` lets a resume/rebuild reuse the already computed whole
    digest while re-chunking the file for a different ``part_size``.
    """
    whole = hashlib.sha256() if whole_sha256 is None else None
    if not parts:
        with open(path, "rb") as handle:
            while True:
                chunk = handle.read(HASH_CHUNK)
                if not chunk:
                    break
                if whole is not None:
                    whole.update(chunk)
        whole_hex = whole.hexdigest() if whole is not None else str(whole_sha256)
        return whole_hex, ()

    filled: list[PlannedPart] = []
    total = 0
    with open(path, "rb") as handle:
        for planned in parts:
            digest = hashlib.sha256()
            remaining = planned.length
            while remaining > 0:
                chunk = handle.read(min(HASH_CHUNK, remaining))
                if not chunk:
                    raise UploadPlanError(
                        "UPLOAD_FILE_READ",
                        "upload.err.file_read",
                        "file ended before the planned part boundary",
                        params={"size": size},
                    )
                if whole is not None:
                    whole.update(chunk)
                digest.update(chunk)
                remaining -= len(chunk)
                total += len(chunk)
            filled.append(
                PlannedPart(
                    part_number=planned.part_number,
                    offset=planned.offset,
                    length=planned.length,
                    sha256=digest.hexdigest(),
                )
            )
    if total != size:
        raise UploadPlanError(
            "UPLOAD_FILE_CHANGED",
            "upload.err.file_changed",
            "file size changed while hashing",
            params={"size": size, "read": total},
        )
    whole_hex = whole.hexdigest() if whole is not None else str(whole_sha256)
    return whole_hex, tuple(filled)


# ---------------------------------------------------------------------------
# Byte source
# ---------------------------------------------------------------------------


class _BoundedReader:
    """A fresh, length-bounded view over an already positioned file object.

    The S3 client may query/seek the body (checksum trailers, retries) even
    though the window itself is fixed; ``seek`` therefore maps positions
    *within the window* onto the underlying handle instead of refusing.
    """

    def __init__(self, handle: IO[bytes], remaining: int) -> None:
        self._handle = handle
        self._base = handle.tell()
        self._length = int(remaining)
        self._remaining = int(remaining)
        self._position = 0

    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0:
            size = self._remaining
        size = min(size, self._remaining)
        if size <= 0:
            return b""
        data = self._handle.read(size)
        self._remaining -= len(data)
        self._position += len(data)
        return data

    def readinto(self, buffer: Any) -> int:
        data = self.read(len(buffer))
        buffer[: len(data)] = data
        return len(data)

    def seek(self, offset: int, whence: int = 0) -> int:
        if whence == 0:
            target = int(offset)
        elif whence == 1:
            target = self._position + int(offset)
        elif whence == 2:
            target = self._length + int(offset)
        else:
            raise ValueError(f"invalid whence {whence!r}")
        if target < 0 or target > self._length:
            raise ValueError("seek outside the bounded window")
        self._handle.seek(self._base + target)
        self._position = target
        self._remaining = self._length - target
        return target

    def tell(self) -> int:
        return self._position

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def close(self) -> None:
        self._handle.close()

    def __enter__(self) -> "_BoundedReader":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class FileByteSource:
    """Re-openable range of a local file; ``open`` always returns a fresh handle."""

    __slots__ = ("path", "offset", "length")

    def __init__(self, path: str, offset: int = 0, length: int | None = None) -> None:
        self.path = path
        self.offset = offset
        self.length = length

    def __len__(self) -> int:
        return int(self.length or 0)

    @property
    def size(self) -> int:
        return int(self.length or 0)

    def open(self, offset: int, length: int) -> _BoundedReader:
        handle = open(self.path, "rb")
        handle.seek(self.offset + offset)
        return _BoundedReader(handle, length)


# ---------------------------------------------------------------------------
# Progress sink adapter
# ---------------------------------------------------------------------------


class EventBusProgressSink:
    """Adapts the engine callback signature to ``EventBus.publish``."""

    def __init__(self, bus: EventBus) -> None:
        self._bus = bus

    def on_progress(self, event: object) -> None:
        self._bus.publish(event)

    def on_finished(self, event: object) -> None:
        self._bus.publish(event)


_REDACT_PATTERN = None
_AUTHORIZATION_LINE = None


def redact(text: str) -> str:
    """Strip credential-bearing header values from free-form diagnostic text."""
    import re

    global _REDACT_PATTERN, _AUTHORIZATION_LINE
    if _REDACT_PATTERN is None:
        _AUTHORIZATION_LINE = re.compile(r"(?im)^\s*authorization\s*:[^\r\n]*")
        _REDACT_PATTERN = re.compile(
            r"(?i)\b(x-amz-[a-z0-9-]+)\b\s*[:=]\s*[^\s,;]+"
        )
    text = _AUTHORIZATION_LINE.sub("Authorization: <redacted>", text)
    return _REDACT_PATTERN.sub(lambda m: f"{m.group(1)}=<redacted>", text)


_PORT_ERROR_MAP: tuple[tuple[type[StorageError], str, str], ...] = (
    (AuthError, "CRED_INVALID", "upload.err.auth"),
    (BucketNotFound, "UPLOAD_BUCKET_MISSING", "upload.err.bucket_missing"),
    (RateLimited, "UPLOAD_RATE_LIMITED", "upload.err.slow_down"),
    (StorageUnavailable, "UPLOAD_NETWORK", "upload.err.network"),
    (ChecksumMismatch, "UPLOAD_CHECKSUM_MISMATCH", "upload.err.checksum"),
    (NoSuchUpload, "UPLOAD_NO_SUCH_UPLOAD", "upload.err.session_expired"),
    (InvalidPart, "UPLOAD_INVALID_PART", "upload.err.invalid_part"),
    (InvalidPartOrder, "UPLOAD_INVALID_PART", "upload.err.invalid_part"),
    (TooManyParts, "UPLOAD_TOO_LARGE", "upload.err.too_large"),
    (EntityTooLarge, "UPLOAD_TOO_LARGE", "upload.err.too_large"),
    (UnsupportedCapability, "UPLOAD_UNSUPPORTED_CAPABILITY", "upload.err.unknown"),
    (ObjectNotFound, "UPLOAD_OBJECT_NOT_FOUND", "upload.err.unknown"),
)


def classify_error(exc: BaseException) -> ErrorInfo:
    """Map a port exception to the stable ``JobFinished`` error code."""
    for kind, code, message_key in _PORT_ERROR_MAP:
        if isinstance(exc, kind):
            detail = getattr(exc, "detail", None) or str(exc)
            return ErrorInfo(code=code, message_key=message_key, detail=redact(detail))
    if isinstance(exc, UploadPlanError):
        return ErrorInfo(
            code=exc.code,
            message_key=exc.message_key,
            params=dict(getattr(exc, "params", {}) or {}),
            detail=str(exc),
        )
    return ErrorInfo(code="UPLOAD_UNKNOWN", message_key="upload.err.unknown", detail=redact(repr(exc)))


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


class UploadEngine:
    """One engine per process (or per active storage backend).

    ``storage`` is the adapter for the active profile's bucket; the app builds a
    new engine when the profile changes.  ``registry`` may be shared with other
    use cases (the ``UPLOAD_IN_PROGRESS`` guard).
    """

    def __init__(
        self,
        *,
        storage: ObjectStorage,
        catalog: CatalogStore,
        clock: Clock,
        config: ConfigStore,
        bus: EventBus | None = None,
        sink: ProgressSink | None = None,
        registry: JobRegistry | None = None,
        sleep: Callable[[float], None] = time.sleep,
        logger: Any | None = None,
    ) -> None:
        if sink is None:
            if bus is None:
                raise ValueError("UploadEngine needs a ProgressSink or an EventBus")
            sink = EventBusProgressSink(bus)
        self._storage = storage
        self._catalog = catalog
        self._clock = clock
        self._config = config
        self._bus = bus
        self._sink = sink
        self._registry = registry or JobRegistry()
        self._sleep = sleep
        self._logger = logger
        self._lock = threading.RLock()
        self._semaphore: threading.BoundedSemaphore | None = None
        self._semaphore_size = 0
        self._shutdown = threading.Event()

    # -- public API ----------------------------------------------------
    @property
    def registry(self) -> JobRegistry:
        return self._registry

    def settings(self) -> UploadSettings:
        return self._config.load().upload

    def plan(
        self,
        path: str,
        *,
        profile_id: int,
        key: str,
        entry_ids: Sequence[int] = (),
        content_type: str = "application/octet-stream",
        settings: UploadSettings | None = None,
    ) -> UploadJob:
        """Preprocess one file and return a ``planned`` job (no network)."""
        settings = settings or self.settings()
        try:
            stat = os.stat(path)
        except OSError as exc:
            raise UploadPlanError(
                "UPLOAD_FILE_READ",
                "upload.err.file_read",
                f"cannot read file: {exc.__class__.__name__}",
            ) from None
        size = int(stat.st_size)
        plan = plan_for_size(size, settings.part_size, settings.single_put_threshold)
        if not plan.ok:
            issue = next(
                issue for issue in plan.issues if issue.severity is Severity.ERROR
            )
            raise UploadPlanError(
                issue.code,
                issue.message_key or "upload.err.unknown",
                "the file cannot be planned",
                params=dict(issue.params),
            )
        if plan.part_count > min(settings.max_parts, MAX_PARTS):
            raise UploadPlanError(
                "UPLOAD_PART_COUNT_OVERFLOW",
                "upload.err.too_large",
                "part count exceeds the configured maximum",
                params={
                    "size": size,
                    "part_size": plan.part_size,
                    "max_parts": min(settings.max_parts, MAX_PARTS),
                },
            )
        whole, parts = hash_file(path, size, plan.parts)
        if plan.mode == "multipart":
            plan = dataclasses.replace(plan, parts=parts)
        job = UploadJob(
            profile_id=profile_id,
            key=key,
            path=path,
            size=size,
            sha256=whole,
            entry_ids=tuple(entry_ids),
            content_type=content_type,
            plan=plan,
            state=UploadState.PLANNED,
            class_a_estimate=plan.estimated_class_a,
            created_at=self._clock.now(),
            updated_at=self._clock.now(),
            file_mtime_ns=int(stat.st_mtime_ns),
        )
        job._part_states = ["planned"] * len(plan.parts)
        return self._registry.add(job)

    def expire_stale_sessions(self, profile_id: int) -> int:
        """Mark sessions older than ``session_ttl`` as expired (no abort)."""
        settings = self.settings()
        now = self._clock.now()
        expired = 0
        for session in self._active_sessions(profile_id):
            age = self._session_age(session, now)
            if age > settings.session_ttl:
                self._end_session(session, UploadSessionState.EXPIRED)
                expired += 1
        return expired

    def recover_interrupted(self, profile_id: int) -> int:
        """Normalize ``objects.state=pending`` left by a crash.

        A pending object with no active session and no running job in this
        engine can only be the residue of a killed process (single PUT has no
        journal by design). It is marked ``failed``; the next publish re-uploads
        it because planning skips only verified ``uploaded`` objects.
        """
        now = self._clock.now()
        session_keys = {session.key for session in self._active_sessions(profile_id)}
        running_keys = {
            job.key
            for job in self._registry.jobs()
            if job.profile_id == profile_id and not job.is_terminal
        }

        def tx(catalog: CatalogSession) -> int:
            recovered = 0
            for record in catalog.objects.list(profile_id):
                if record.state is not ObjectState.PENDING:
                    continue
                if record.key in session_keys or record.key in running_keys:
                    continue
                catalog.objects.update(
                    dataclasses.replace(record, state=ObjectState.FAILED), now=now
                )
                recovered += 1
            return recovered

        return int(self._write(tx))

    def pause(self, job_id: str) -> None:
        job = self._require_job(job_id)
        with job._lock:
            job._pause_requested = True
            job._resume_event.clear()

    def resume(self, job_id: str) -> None:
        job = self._require_job(job_id)
        with job._lock:
            job._pause_requested = False
            job._resume_event.set()

    def cancel(self, job_id: str) -> None:
        job = self._require_job(job_id)
        with job._lock:
            job._cancel_requested = True
            job._resume_event.set()

    def shutdown(self) -> None:
        self._shutdown.set()
        for job in self._registry.jobs():
            with job._lock:
                job._cancel_requested = True
                job._resume_event.set()

    def _wait_until_runnable(self, job: UploadJob) -> bool:
        """Block a paused job *before* the first request (single PUT included).

        Returns ``False`` when the job was canceled (or the engine shut down)
        while waiting; the caller finishes it as canceled without sending bytes.
        """
        while True:
            with job._lock:
                paused = bool(job._pause_requested)
                canceled = bool(job._cancel_requested)
            if canceled or self._shutdown.is_set():
                return False
            if not paused:
                if job.state is UploadState.PAUSED:
                    job.state = UploadState.RUNNING
                return True
            if job.state is not UploadState.PAUSED:
                job.state = UploadState.PAUSED
            self._sleep(0.05)

    def run(self, job: UploadJob, *, settings: UploadSettings | None = None) -> UploadJob:
        """Run a planned job to a terminal state (blocking, no exceptions for
        transfer failures — those become ``JobFinished(failed)``)."""
        settings = settings or self.settings()
        job._progress_interval = 1.0 / max(float(settings.progress_hz), 0.1)
        self._registry.begin(job)
        try:
            with job._lock:
                if job.is_terminal:
                    # Explicit retry of a failed/canceled job reuses the same
                    # breakpoint; only the run-local terminal guard resets.
                    job._finished = False
                    job.error = None
                    job.state = UploadState.RUNNING
            job.state = UploadState.RUNNING
            job.attempt += 1
            job.started_at = job.started_at or self._clock.now()
            job.updated_at = self._clock.now()
            self._check_file_identity(job)
            if not self._wait_until_runnable(job):
                self._finish(job, "canceled")
                return job
            if job.plan is None:
                raise _EngineFailure("UPLOAD_UNKNOWN", "upload.err.unknown", "job has no plan")
            if job.plan.mode == "single":
                self._run_single(job, settings)
            else:
                self._run_multipart(job, settings)
            if not job.is_terminal:
                if job._cancel_requested:
                    self._finish(job, "canceled")
                else:
                    self._finish(job, "succeeded")
        except _EngineFailure as exc:
            self._finish(job, "failed", exc.error_info())
        except StorageError as exc:
            self._finish(job, "failed", classify_error(exc))
        except Exception as exc:  # pragma: no cover - defensive
            self._finish(job, "failed", classify_error(exc))
        finally:
            self._registry.end(job)
        return job

    # -- catalog helpers ----------------------------------------------
    def _read(self, fn: Callable[[CatalogSession], Any]) -> Any:
        with self._catalog.read() as session:
            return fn(session)

    def _write(self, fn: Callable[[CatalogSession], Any]) -> Any:
        return self._catalog.write(fn)

    def _require_job(self, job_id: str) -> UploadJob:
        job = self._registry.get(job_id)
        if job is None:
            raise KeyError(f"unknown job {job_id!r}")
        return job

    def _active_sessions(self, profile_id: int) -> tuple[UploadSession, ...]:
        return tuple(self._read(lambda s: tuple(s.uploads.list_active(profile_id))))

    def _session_age(self, session: UploadSession, now: datetime) -> float:
        start = session.updated_at or session.created_at or now
        try:
            return (now - start).total_seconds()
        except TypeError:  # naive datetime from a lenient adapter
            return 0.0

    def _capabilities(self, profile_id: int) -> StorageCapabilities | None:
        row: ProfileCapability | None = self._read(lambda s: s.capabilities.get(profile_id))
        if row is None:
            return None
        return StorageCapabilities(
            s3_standard=row.s3_standard,
            sha256_single_put=row.sha256_single_put,
            sha256_multipart_part=row.sha256_multipart_part,
            multipart=row.multipart,
            degraded=(),
            probe_version=row.probe_version,
            probed_at=row.probed_at,
        )

    def _record_degraded(self, profile_id: int, code: DegradedCode) -> None:
        """Best-effort capability downgrade discovered by a real upload."""

        def tx(session: CatalogSession) -> None:
            row = session.capabilities.get(profile_id)
            if row is None:
                return
            codes = list(row.degraded_codes)
            if code.value not in codes:
                codes.append(code.value)
                session.capabilities.replace(
                    dataclasses.replace(row, degraded_codes=tuple(sorted(codes))),
                    expected_revision=row.revision,
                )

        try:
            self._write(tx)
        except Exception:  # pragma: no cover - diagnostics only
            pass

    # -- file identity -------------------------------------------------
    def _check_file_identity(self, job: UploadJob) -> None:
        try:
            stat = os.stat(job.path)
        except OSError:
            raise _EngineFailure(
                "UPLOAD_FILE_READ", "upload.err.file_read", "local file is no longer readable"
            ) from None
        if int(stat.st_size) != job.size:
            raise _EngineFailure(
                "UPLOAD_FILE_CHANGED", "upload.err.file_changed", "file size changed after planning"
            )
        if job.file_mtime_ns and int(stat.st_mtime_ns) != job.file_mtime_ns:
            try:
                with open(job.path, "rb") as handle:
                    digest = hashlib.sha256()
                    while True:
                        chunk = handle.read(HASH_CHUNK)
                        if not chunk:
                            break
                        digest.update(chunk)
            except OSError:
                raise _EngineFailure(
                    "UPLOAD_FILE_READ", "upload.err.file_read", "local file is no longer readable"
                ) from None
            if digest.hexdigest() != job.sha256:
                raise _EngineFailure(
                    "UPLOAD_FILE_CHANGED",
                    "upload.err.file_changed",
                    "file content changed after planning",
                )
            job.file_mtime_ns = int(stat.st_mtime_ns)

    def _verify_local_unchanged(self, job: UploadJob, *, force_hash: bool) -> None:
        """Refuse to finalize when the bytes on disk no longer match the plan.

        Remote checksum evidence (full object or per-part composite) already
        proves the uploaded bytes; when the backend returned only size/ETag
        (``LOCAL_ONLY``), re-hash the local file so a source edit during the
        upload cannot be recorded as a good object.
        """
        try:
            stat = os.stat(job.path)
        except OSError:
            self._mark_corrupt(job)
            raise _EngineFailure(
                "UPLOAD_FILE_READ",
                "upload.err.file_read",
                "local file disappeared before finalize",
            ) from None
        if int(stat.st_size) != job.size:
            self._mark_corrupt(job)
            raise _EngineFailure(
                "UPLOAD_FILE_CHANGED",
                "upload.err.file_changed",
                "file size changed while uploading",
            )
        if not force_hash and int(stat.st_mtime_ns) == job.file_mtime_ns:
            return
        digest = hashlib.sha256()
        try:
            with open(job.path, "rb") as handle:
                for chunk in iter(lambda: handle.read(HASH_CHUNK), b""):
                    digest.update(chunk)
        except OSError:
            self._mark_corrupt(job)
            raise _EngineFailure(
                "UPLOAD_FILE_READ",
                "upload.err.file_read",
                "local file is no longer readable",
            ) from None
        if digest.hexdigest() != job.sha256:
            self._mark_corrupt(job)
            raise _EngineFailure(
                "UPLOAD_FILE_CHANGED",
                "upload.err.file_changed",
                "file content changed while uploading",
            )

    # -- single PUT ----------------------------------------------------
    def _run_single(self, job: UploadJob, settings: UploadSettings) -> None:
        caps = self._capabilities(job.profile_id)
        use_checksum = True if caps is None else bool(caps.sha256_single_put)
        self._write_object_state(
            job, ObjectState.PENDING, size=job.size, checksum_level=ChecksumLevel.NONE
        )

        def put(checksum: bool) -> RemoteObjectMeta:
            source = FileByteSource(job.path, 0, job.size)
            return self._storage.put_object(
                ObjectKey(job.key),
                source,
                length=job.size,
                sha256=Sha256(job.sha256) if checksum else None,
                content_type=job.content_type,
            )

        try:
            meta = self._with_retries(
                job,
                settings,
                lambda: put(use_checksum),
                max_attempts=settings.max_attempts_per_part,
            )
        except UnsupportedCapability:
            if not use_checksum:
                raise
            use_checksum = False
            self._record_degraded(job.profile_id, DegradedCode.CHECKSUM_SINGLE_PUT_UNSUPPORTED)
            meta = self._with_retries(
                job,
                settings,
                lambda: put(False),
                max_attempts=settings.max_attempts_per_part,
            )
        job.class_a_estimate = 1
        if job._cancel_requested:
            # Cancel landed while the single PUT was in flight. The object may
            # exist remotely; the durable evidence stays PENDING so the next
            # publish overwrites it, and the job finishes canceled.
            return
        head = self._storage.head_or_none(ObjectKey(job.key))
        level = self._verify_head(job, head, single=True)
        self._verify_local_unchanged(job, force_hash=level is not ChecksumLevel.FULL_OBJECT)
        self._finalize_success(job, None, level, head or meta)

    def _verify_head(
        self,
        job: UploadJob,
        head: RemoteObjectMeta | None,
        *,
        single: bool,
    ) -> ChecksumLevel:
        if head is None or head.size != job.size:
            self._mark_corrupt(job)
            raise _EngineFailure(
                "UPLOAD_CHECKSUM_MISMATCH",
                "upload.err.checksum",
                "remote object size does not match the plan",
            )
        level = head.checksum_level
        if level is ChecksumLevel.FULL_OBJECT and head.sha256:
            if head.sha256 != job.sha256:
                self._mark_corrupt(job)
                raise _EngineFailure(
                    "UPLOAD_CHECKSUM_MISMATCH",
                    "upload.err.checksum",
                    "remote whole-object SHA-256 does not match",
                )
            return ChecksumLevel.FULL_OBJECT
        if level is ChecksumLevel.COMPOSITE and head.sha256 and not single:
            expected = self._composite_digest(job)
            if expected is not None and head.sha256 != expected:
                self._mark_corrupt(job)
                raise _EngineFailure(
                    "UPLOAD_CHECKSUM_MISMATCH",
                    "upload.err.checksum",
                    "remote composite checksum does not match",
                )
            return ChecksumLevel.COMPOSITE
        return ChecksumLevel.LOCAL_ONLY

    def _composite_digest(self, job: UploadJob) -> str | None:
        plan: PartPlan = job.plan
        digests = []
        for part in plan.parts:
            if not part.sha256:
                return None
            try:
                digests.append(bytes.fromhex(part.sha256))
            except ValueError:
                return None
        if not digests:
            return None
        return hashlib.sha256(b"".join(digests)).hexdigest()

    # -- multipart -----------------------------------------------------
    def _run_multipart(self, job: UploadJob, settings: UploadSettings) -> None:
        caps = self._capabilities(job.profile_id)
        checksum_enabled = True if caps is None else bool(caps.sha256_multipart_part)
        plan: PartPlan = job.plan
        rebuilds = 0
        while True:
            session = self._select_session(job, settings)
            if session is not None and session.part_size != plan.part_size:
                plan = self._replan(job, session.part_size)
                self._rewrite_journal(session, plan)
            if session is None:
                session = self._create_session(job, plan, checksum=checksum_enabled)
            elif session.state is UploadSessionState.COMPLETING:
                if self._resume_completed(job, session):
                    return
                self._end_session(session, UploadSessionState.EXPIRED)
                session = None
                if rebuilds >= 1:
                    raise _EngineFailure(
                        "UPLOAD_NO_SUCH_UPLOAD",
                        "upload.err.session_expired",
                        "upload session could not be completed or rebuilt",
                    )
                rebuilds += 1
                continue
            else:
                confirmed = self._reconcile(job, session, plan)
                if confirmed is None:
                    if rebuilds >= 1:
                        raise _EngineFailure(
                            "UPLOAD_NO_SUCH_UPLOAD",
                            "upload.err.session_expired",
                            "upload session expired twice",
                        )
                    rebuilds += 1
                    continue
            try:
                outcome = self._upload_missing(job, session, plan, settings)
            except _RebuildSession:
                if rebuilds >= 1:
                    raise _EngineFailure(
                        "UPLOAD_NO_SUCH_UPLOAD",
                        "upload.err.session_expired",
                        "upload session expired twice",
                    ) from None
                rebuilds += 1
                checksum_enabled = False if job._checksum_disabled else checksum_enabled
                continue
            if outcome == "canceled":
                return
            try:
                level, head = self._complete_and_verify(job, session, plan, settings)
            except _RebuildSession:
                if rebuilds >= 1:
                    raise _EngineFailure(
                        "UPLOAD_NO_SUCH_UPLOAD",
                        "upload.err.session_expired",
                        "upload session expired twice",
                    ) from None
                rebuilds += 1
                continue
            self._verify_local_unchanged(
                job,
                force_hash=level
                not in (ChecksumLevel.FULL_OBJECT, ChecksumLevel.COMPOSITE),
            )
            self._finalize_success(job, session, level, head)
            return

    def _replan(self, job: UploadJob, part_size: int) -> PartPlan:
        boundaries = plan_parts(job.size, part_size)
        whole, parts = hash_file(
            job.path, job.size, boundaries, whole_sha256=job.sha256
        )
        plan = PartPlan(
            size=job.size,
            mode="multipart",
            part_size=part_size,
            parts=parts,
            estimated_class_a=estimated_class_a("multipart", len(parts)),
        )
        job.plan = plan
        job._part_states = ["planned"] * len(parts)
        return plan

    def _select_session(self, job: UploadJob, settings: UploadSettings) -> UploadSession | None:
        now = self._clock.now()
        for session in self._active_sessions(job.profile_id):
            if session.key != job.key:
                continue
            if self._session_age(session, now) > settings.session_ttl:
                self._end_session(session, UploadSessionState.EXPIRED)
                continue
            if session.sha256 == job.sha256 and session.size == job.size:
                job.session_id = session.id
                job.upload_id = session.upload_id
                return session
            # Content changed locally: this breakpoint can never resume.
            self._abort_session(session)
        return None

    def _end_session(self, session: UploadSession, state: UploadSessionState) -> None:
        now = self._clock.now()

        def tx(catalog: CatalogSession) -> None:
            current = catalog.uploads.get(session.id) if session.id is not None else None
            if current is None:
                return
            catalog.uploads.update(
                dataclasses.replace(current, state=state, updated_at=now), now=now
            )
            for part in catalog.upload_parts.list(int(current.id)):
                catalog.upload_parts.delete(
                    int(current.id),
                    part.part_number,
                    expected_revision=part.revision,
                )

        self._write(tx)

    def _abort_session(self, session: UploadSession) -> None:
        self._end_session(session, UploadSessionState.ABORTED)
        self._abort_remote(session)

    def _abort_remote(self, session: UploadSession) -> None:
        try:
            self._storage.abort(ObjectKey(session.key), session.upload_id)
        except StorageError:
            pass

    def _create_session(
        self, job: UploadJob, plan: PartPlan, *, checksum: bool
    ) -> UploadSession:
        use_checksum = checksum
        try:
            upload_id = self._storage.create_multipart(
                ObjectKey(job.key), content_type=job.content_type, checksum=use_checksum
            )
        except UnsupportedCapability:
            if not use_checksum:
                raise
            use_checksum = False
            self._record_degraded(
                job.profile_id, DegradedCode.CHECKSUM_MULTIPART_UNSUPPORTED
            )
            upload_id = self._storage.create_multipart(
                ObjectKey(job.key), content_type=job.content_type, checksum=False
            )
        session = UploadSession(
            profile_id=job.profile_id,
            key=job.key,
            size=job.size,
            sha256=job.sha256,
            upload_id=upload_id,
            part_size=plan.part_size,
            state=UploadSessionState.PENDING,
            attempts=job.attempt,
            created_at=self._clock.now(),
            updated_at=self._clock.now(),
        )
        now = self._clock.now()
        session = self._write(lambda s: s.uploads.insert(session, now=now))
        job.session_id = session.id
        job.upload_id = session.upload_id
        self._write(
            lambda s: s.upload_parts.insert_many(
                [self._planned_part_row(session, part) for part in plan.parts], now=now
            )
        )
        self._write(
            lambda s: s.uploads.update(
                dataclasses.replace(
                    session, state=UploadSessionState.UPLOADING, updated_at=now
                ),
                now=now,
            )
        )
        job.class_a_estimate = job.plan.estimated_class_a
        return session

    @staticmethod
    def _planned_part_row(session: UploadSession, part: PlannedPart) -> UploadPart:
        return UploadPart(
            session_id=int(session.id),
            part_number=part.part_number,
            size=part.length,
            checksum_sha256=part.sha256,
            state=UploadPartState.PLANNED,
        )

    def _rewrite_journal(self, session: UploadSession, plan: PartPlan) -> None:
        now = self._clock.now()

        def tx(catalog: CatalogSession) -> None:
            for part in catalog.upload_parts.list(int(session.id)):
                catalog.upload_parts.delete(
                    int(session.id),
                    part.part_number,
                    expected_revision=part.revision,
                )
            catalog.upload_parts.insert_many(
                [self._planned_part_row(session, part) for part in plan.parts], now=now
            )

        self._write(tx)

    def _list_parts_all(self, job: UploadJob, session: UploadSession) -> dict[int, RemotePart]:
        remote: dict[int, RemotePart] = {}
        marker: str | None = None
        while True:
            page: PartPage = self._storage.list_parts(
                ObjectKey(job.key), session.upload_id, marker
            )
            for part in page.parts:
                remote[part.part_number] = part
            if not page.is_truncated:
                break
            if page.next_marker is None:
                raise StorageError(
                    "ListParts returned a truncated page without NextPartNumberMarker"
                )
            marker = page.next_marker
        return remote

    def _reconcile(
        self, job: UploadJob, session: UploadSession, plan: PartPlan
    ) -> dict[int, RemotePart] | None:
        try:
            remote = self._list_parts_all(job, session)
        except NoSuchUpload:
            self._end_session(session, UploadSessionState.EXPIRED)
            return None
        journal = {
            part.part_number: part
            for part in self._read(lambda s: tuple(s.upload_parts.list(int(session.id))))
        }
        expected = {part.part_number: part for part in plan.parts}
        confirmed: dict[int, RemotePart] = {}
        for number, remote_part in remote.items():
            planned = expected.get(number)
            cached = journal.get(number)
            if planned is None or remote_part.size != planned.length:
                continue
            if remote_part.checksum_sha256 and planned.sha256:
                if remote_part.checksum_sha256 != planned.sha256:
                    continue
            elif remote_part.etag and cached is not None and cached.etag:
                if remote_part.etag != cached.etag:
                    continue
            else:
                # No checksum and no ETag to compare: never trust it, re-send.
                continue
            confirmed[number] = remote_part
        now = self._clock.now()
        rows: list[UploadPart] = []
        for number, planned in expected.items():
            cached = journal.get(number)
            if number in confirmed:
                remote_part = confirmed[number]
                rows.append(
                    UploadPart(
                        session_id=int(session.id),
                        part_number=number,
                        size=remote_part.size,
                        etag=remote_part.etag or "",
                        checksum_sha256=remote_part.checksum_sha256 or planned.sha256,
                        state=UploadPartState.UPLOADED,
                        updated_at=now,
                    )
                )
            else:
                rows.append(
                    UploadPart(
                        session_id=int(session.id),
                        part_number=number,
                        size=planned.length,
                        etag="",
                        checksum_sha256=planned.sha256,
                        state=UploadPartState.PLANNED,
                        updated_at=now,
                    )
                )
        def tx(catalog: CatalogSession) -> None:
            current_parts = {
                part.part_number: part
                for part in catalog.upload_parts.list(int(session.id))
            }
            inserts: list[UploadPart] = []
            for row in rows:
                existing = current_parts.get(row.part_number)
                if existing is None:
                    inserts.append(row)
                else:
                    catalog.upload_parts.update(
                        dataclasses.replace(
                            existing,
                            etag=row.etag,
                            checksum_sha256=row.checksum_sha256,
                            size=row.size,
                            state=row.state,
                            updated_at=now,
                        ),
                        now=now,
                    )
            if inserts:
                catalog.upload_parts.insert_many(inserts, now=now)
            current = catalog.uploads.get(int(session.id))
            if current is not None:
                catalog.uploads.update(
                    dataclasses.replace(
                        current,
                        state=UploadSessionState.UPLOADING,
                        attempts=job.attempt,
                        updated_at=now,
                    ),
                    now=now,
                )

        self._write(tx)
        job.class_a_estimate = max(job.class_a_estimate, plan.estimated_class_a) + 1
        job.uploaded_bytes = sum(part.length for number, part in expected.items() if number in confirmed)
        job.parts_done = len(confirmed)
        states = getattr(job, "_part_states", None)
        if states is None or len(states) != len(plan.parts):
            states = ["planned"] * len(plan.parts)
            job._part_states = states
        for number in confirmed:
            if 0 < number <= len(states):
                states[number - 1] = "uploaded"
        self._emit_progress(job, force=True)
        return confirmed

    def _resume_completed(self, job: UploadJob, session: UploadSession) -> bool:
        """Session was ``completing`` when the process died: ``head`` decides."""
        try:
            head = self._storage.head_or_none(ObjectKey(job.key))
        except StorageError:
            head = None
        if head is None or head.size != job.size:
            return False
        level = self._verify_head(job, head, single=False)
        self._finalize_success(job, session, level, head)
        return True

    # -- part transfer -------------------------------------------------
    def _upload_missing(
        self,
        job: UploadJob,
        session: UploadSession,
        plan: PartPlan,
        settings: UploadSettings,
    ) -> str:
        journal = {
            part.part_number: part
            for part in self._read(lambda s: tuple(s.upload_parts.list(int(session.id))))
        }
        pending = [
            planned
            for planned in plan.parts
            if journal.get(planned.part_number) is None
            or journal[planned.part_number].state is not UploadPartState.UPLOADED
        ]
        uploaded_numbers = {
            number
            for number, part in journal.items()
            if part.state is UploadPartState.UPLOADED
        }
        job.parts_done = len(uploaded_numbers)
        job.uploaded_bytes = sum(
            planned.length for planned in plan.parts if planned.part_number in uploaded_numbers
        )
        if len(job._part_states) != len(plan.parts):
            job._part_states = ["planned"] * len(plan.parts)
        for number in uploaded_numbers:
            if 0 < number <= len(job._part_states):
                job._part_states[number - 1] = "uploaded"
        if not pending:
            return "done"

        limit = max(1, int(settings.max_parts_in_flight))
        self._ensure_semaphore(limit)
        assert self._semaphore is not None
        checksum_enabled = not job._checksum_disabled
        futures = {}
        index = 0
        executor = ThreadPoolExecutor(
            max_workers=limit, thread_name_prefix=f"part-{job.id[:6]}"
        )
        try:
            while True:
                while (
                    index < len(pending)
                    and len(futures) < limit
                    and not job._pause_requested
                    and not job._cancel_requested
                    and not self._shutdown.is_set()
                ):
                    planned = pending[index]
                    index += 1
                    self._semaphore.acquire()
                    future = executor.submit(
                        self._upload_one_part,
                        job,
                        session,
                        planned,
                        settings,
                        checksum_enabled,
                    )
                    futures[future] = planned
                if job._cancel_requested or self._shutdown.is_set():
                    if not futures:
                        job.state = UploadState.CANCELING
                        return "canceled"
                if job._pause_requested and not futures:
                    if not self._wait_while_paused(job):
                        job.state = UploadState.CANCELING
                        return "canceled"
                    continue
                if not futures:
                    break
                done, _ = wait(tuple(futures), return_when=FIRST_COMPLETED)
                for future in done:
                    planned = futures.pop(future)
                    self._semaphore.release()
                    error = future.exception()
                    if error is None:
                        remote_part = future.result()
                        with job._lock:
                            job._consecutive_failures = 0
                            job.uploaded_bytes += remote_part.size
                            job.parts_done += 1
                            if 0 < planned.part_number <= len(job._part_states):
                                job._part_states[planned.part_number - 1] = "uploaded"
                        self._emit_progress(job)
                        continue
                    if isinstance(error, _RebuildSession):
                        raise error
                    if isinstance(error, _EngineFailure):
                        raise error
                    if isinstance(
                        error,
                        (
                            AuthError,
                            BucketNotFound,
                            TooManyParts,
                            EntityTooLarge,
                            UnsupportedCapability,
                        ),
                    ):
                        raise error
                    with job._lock:
                        job._consecutive_failures += 1
                        consecutive = job._consecutive_failures
                    if consecutive >= int(settings.circuit_failures):
                        raise _EngineFailure(
                            "UPLOAD_RETRY_EXHAUSTED",
                            "upload.err.retry_exhausted",
                            f"{consecutive} consecutive part failures",
                        )
            if job._cancel_requested or self._shutdown.is_set():
                job.state = UploadState.CANCELING
                return "canceled"
            return "done"
        finally:
            executor.shutdown(wait=True)
            for _future in list(futures):
                try:
                    self._semaphore.release()
                except ValueError:  # pragma: no cover - defensive
                    pass

    def _ensure_semaphore(self, limit: int) -> None:
        with self._lock:
            if self._semaphore is None or self._semaphore_size != limit:
                self._semaphore = threading.BoundedSemaphore(limit)
                self._semaphore_size = limit

    def _wait_while_paused(self, job: UploadJob) -> bool:
        with job._lock:
            job.state = UploadState.PAUSED
            job._resume_event.clear()
        self._emit_progress(job, force=True)
        while not job._cancel_requested and not self._shutdown.is_set():
            if job._resume_event.wait(0.05):
                break
        if job._cancel_requested or self._shutdown.is_set():
            return False
        with job._lock:
            job.state = UploadState.RUNNING
        self._emit_progress(job, force=True)
        return True

    def _upload_one_part(
        self,
        job: UploadJob,
        session: UploadSession,
        planned: PlannedPart,
        settings: UploadSettings,
        checksum_enabled: bool,
    ) -> RemotePart:
        attempt = 0
        while True:
            attempt += 1
            checksum = checksum_enabled and not job._checksum_disabled
            self._set_part_state(job, session, planned, UploadPartState.UPLOADING)
            try:
                remote_part = self._storage.upload_part(
                    ObjectKey(job.key),
                    session.upload_id,
                    planned.part_number,
                    FileByteSource(job.path, planned.offset, planned.length),
                    length=planned.length,
                    sha256=Sha256(planned.sha256) if checksum else None,
                )
            except UnsupportedCapability:
                self._set_part_state(job, session, planned, UploadPartState.FAILED)
                if not checksum:
                    raise
                with job._lock:
                    job._checksum_disabled = True
                self._record_degraded(
                    job.profile_id, DegradedCode.CHECKSUM_MULTIPART_UNSUPPORTED
                )
                if attempt >= int(settings.max_attempts_per_part):
                    raise
                continue
            except NoSuchUpload:
                self._set_part_state(job, session, planned, UploadPartState.FAILED)
                raise _RebuildSession() from None
            except (StorageUnavailable, RateLimited, ChecksumMismatch) as exc:
                self._set_part_state(job, session, planned, UploadPartState.FAILED)
                max_attempts = int(settings.max_attempts_per_part)
                if isinstance(exc, ChecksumMismatch):
                    max_attempts = min(max_attempts, 2)
                if attempt >= max_attempts:
                    raise
                with job._lock:
                    job._retries_total += 1
                    budget = job._retries_total
                if budget > int(settings.job_retry_budget):
                    raise _EngineFailure(
                        "UPLOAD_RETRY_EXHAUSTED",
                        "upload.err.retry_exhausted",
                        "job retry budget exhausted",
                    ) from exc
                delay = self._backoff(attempt, settings, getattr(exc, "retry_after", None))
                self._sleep(delay)
                continue
            except StorageError as exc:
                self._set_part_state(job, session, planned, UploadPartState.FAILED)
                info = classify_error(exc)
                raise _EngineFailure(
                    info.code,
                    info.message_key,
                    str(exc),
                    detail=getattr(exc, "detail", None) or str(exc),
                ) from exc
            else:
                self._set_part_state(
                    job,
                    session,
                    planned,
                    UploadPartState.UPLOADED,
                    etag=remote_part.etag or "",
                    checksum=remote_part.checksum_sha256 or planned.sha256,
                )
                return remote_part

    def _set_part_state(
        self,
        job: UploadJob,
        session: UploadSession,
        planned: PlannedPart,
        state: UploadPartState,
        *,
        etag: str = "",
        checksum: str | None = None,
    ) -> None:
        now = self._clock.now()

        def tx(catalog: CatalogSession) -> None:
            current = None
            for existing in catalog.upload_parts.list(int(session.id)):
                if existing.part_number == planned.part_number:
                    current = existing
                    break
            if current is None:
                catalog.upload_parts.insert_many(
                    [
                        UploadPart(
                            session_id=int(session.id),
                            part_number=planned.part_number,
                            size=planned.length,
                            etag=etag,
                            checksum_sha256=checksum or planned.sha256,
                            state=state,
                            updated_at=now,
                        )
                    ],
                    now=now,
                )
            else:
                catalog.upload_parts.update(
                    dataclasses.replace(
                        current,
                        size=planned.length,
                        etag=etag,
                        checksum_sha256=checksum or planned.sha256,
                        state=state,
                        updated_at=now,
                    ),
                    now=now,
                )

        try:
            self._write(tx)
        except Exception:  # pragma: no cover - journal writes must not mask transfer errors
            pass
        with job._lock:
            if len(job._part_states) == len(job.plan.parts):
                value = "uploaded" if state is UploadPartState.UPLOADED else (
                    "failed" if state is UploadPartState.FAILED else "uploading"
                )
                job._part_states[planned.part_number - 1] = value

    def _backoff(
        self,
        attempt: int,
        settings: UploadSettings,
        retry_after: float | None,
    ) -> float:
        base = min(float(settings.retry_cap), float(settings.retry_base) * (2 ** (attempt - 1)))
        delay = base / 2 + random.uniform(0, base / 2)
        if retry_after is not None:
            delay = max(delay, min(60.0, max(1.0, float(retry_after))))
        return delay

    def _with_retries(
        self,
        job: UploadJob,
        settings: UploadSettings,
        fn: Callable[[], Any],
        *,
        max_attempts: int,
    ) -> Any:
        attempt = 0
        while True:
            attempt += 1
            try:
                return fn()
            except UnsupportedCapability:
                raise
            except StorageError as exc:
                if not getattr(exc, "retryable", False):
                    raise
                if attempt >= max_attempts:
                    raise
                with job._lock:
                    job._retries_total += 1
                    budget = job._retries_total
                if budget > int(settings.job_retry_budget):
                    raise _EngineFailure(
                        "UPLOAD_RETRY_EXHAUSTED",
                        "upload.err.retry_exhausted",
                        "job retry budget exhausted",
                    ) from exc
                self._sleep(self._backoff(attempt, settings, getattr(exc, "retry_after", None)))

    # -- completion / verification ------------------------------------
    def _complete_and_verify(
        self,
        job: UploadJob,
        session: UploadSession,
        plan: PartPlan,
        settings: UploadSettings,
    ) -> tuple[ChecksumLevel, RemoteObjectMeta]:
        journal = {
            part.part_number: part
            for part in self._read(lambda s: tuple(s.upload_parts.list(int(session.id))))
        }
        missing = [
            planned.part_number
            for planned in plan.parts
            if journal.get(planned.part_number) is None
            or journal[planned.part_number].state is not UploadPartState.UPLOADED
            or not journal[planned.part_number].etag
        ]
        if missing:
            raise _EngineFailure(
                "UPLOAD_PART_RETRY_EXHAUSTED",
                "upload.err.retry_exhausted",
                "parts are not uploaded",
                detail=f"missing parts: {missing[:5]}",
            )
        job.state = UploadState.VERIFYING
        now = self._clock.now()

        def tx(catalog: CatalogSession) -> None:
            current = catalog.uploads.get(int(session.id))
            if current is not None:
                catalog.uploads.update(
                    dataclasses.replace(
                        current,
                        state=UploadSessionState.COMPLETING,
                        updated_at=now,
                    ),
                    now=now,
                )

        self._write(tx)
        try:
            head = self._complete_remote(job, session, plan, journal)
        except NoSuchUpload:
            head = self._storage.head_or_none(ObjectKey(job.key))
            if head is None or head.size != job.size:
                raise _RebuildSession() from None
            level = self._verify_head(job, head, single=False)
            return level, head
        except (InvalidPart, InvalidPartOrder):
            confirmed = self._reconcile(job, session, plan)
            if confirmed is None:
                raise _RebuildSession() from None
            journal = {
                part.part_number: part
                for part in self._read(lambda s: tuple(s.upload_parts.list(int(session.id))))
            }
            try:
                head = self._complete_remote(job, session, plan, journal)
            except (InvalidPart, InvalidPartOrder):
                raise _EngineFailure(
                    "UPLOAD_INVALID_PART",
                    "upload.err.invalid_part",
                    "completion rejected the uploaded parts after reconciliation",
                ) from None
        if head.size != job.size:
            self._mark_corrupt(job)
            raise _EngineFailure(
                "UPLOAD_CHECKSUM_MISMATCH",
                "upload.err.checksum",
                "remote object size differs after Complete",
            )
        verified_head = self._storage.head_or_none(ObjectKey(job.key))
        level = self._verify_head(job, verified_head, single=False)
        return level, verified_head

    def _complete_remote(
        self,
        job: UploadJob,
        session: UploadSession,
        plan: PartPlan,
        journal: dict[int, UploadPart],
    ) -> RemoteObjectMeta:
        parts: list[RemotePart] = []
        checksum_enabled = not job._checksum_disabled
        for planned in plan.parts:
            row = journal[planned.part_number]
            parts.append(
                RemotePart(
                    part_number=planned.part_number,
                    etag=row.etag,
                    checksum_sha256=Sha256(row.checksum_sha256) if (
                        checksum_enabled and row.checksum_sha256
                    ) else None,
                    size=planned.length,
                )
            )
        return self._storage.complete(ObjectKey(job.key), session.upload_id, tuple(parts))

    @staticmethod
    def _store_object(
        catalog: CatalogSession,
        *,
        profile_id: int,
        key: str,
        now: datetime,
        **fields: Any,
    ) -> None:
        """ORM-safe object cache write: insert when absent, optimistic update."""
        current = catalog.objects.get(profile_id, key)
        if current is None:
            record = ObjectRecord(profile_id=profile_id, key=key, last_seen_at=now)
            catalog.objects.insert(
                dataclasses.replace(record, **fields, last_seen_at=now), now=now
            )
        else:
            catalog.objects.update(
                dataclasses.replace(current, **fields, last_seen_at=now), now=now
            )

    def _write_object_state(
        self,
        job: UploadJob,
        state: ObjectState,
        *,
        size: int | None,
        checksum_level: ChecksumLevel = ChecksumLevel.NONE,
    ) -> None:
        now = self._clock.now()

        def tx(catalog: CatalogSession) -> None:
            self._store_object(
                catalog,
                profile_id=job.profile_id,
                key=job.key,
                now=now,
                size=size,
                checksum_level=checksum_level,
                state=state,
            )

        self._write(tx)

    def _mark_corrupt(self, job: UploadJob) -> None:
        now = self._clock.now()

        def tx(catalog: CatalogSession) -> list[Any]:
            self._store_object(
                catalog,
                profile_id=job.profile_id,
                key=job.key,
                now=now,
                size=job.size,
                state=ObjectState.CORRUPT,
            )
            return self._set_entries_status(catalog, job, EntryStatus.FAILED, now)

        try:
            updated = self._write(tx)
        except Exception:  # pragma: no cover - diagnostics only
            return
        self._publish_entry_events(updated, now)

    def _set_entries_status(
        self,
        catalog: CatalogSession,
        job: UploadJob,
        status: EntryStatus,
        now: datetime,
    ) -> list[Any]:
        updated = []
        for entry_id in job.entry_ids:
            entry = catalog.entries.get(entry_id)
            if entry is None or entry.status is status:
                continue
            updated.append(
                catalog.entries.update(
                    dataclasses.replace(entry, status=status, needs_reexport=True),
                    now=now,
                )
            )
        return updated

    def _publish_entry_events(self, entries: Sequence[Any], at: datetime) -> None:
        if self._bus is None:
            return
        for entry in entries:
            try:
                self._bus.publish(
                    EntryChanged(
                        entry_id=int(entry.id),
                        profile_id=int(entry.profile_id),
                        change="status",
                        revision=int(entry.revision),
                        fields=("status",),
                        at=at,
                    )
                )
            except Exception:  # pragma: no cover - event delivery is best effort
                pass

    def _finalize_success(
        self,
        job: UploadJob,
        session: UploadSession | None,
        level: ChecksumLevel,
        head: RemoteObjectMeta,
    ) -> None:
        now = self._clock.now()
        checksum_sha256 = (
            job.sha256
            if level is ChecksumLevel.FULL_OBJECT
            else (head.sha256 if level is ChecksumLevel.COMPOSITE else None)
        )

        def tx(catalog: CatalogSession) -> list[Any]:
            self._store_object(
                catalog,
                profile_id=job.profile_id,
                key=job.key,
                now=now,
                size=head.size,
                etag=head.etag,
                checksum_sha256=checksum_sha256,
                checksum_level=level,
                last_modified=head.last_modified,
                state=ObjectState.UPLOADED,
                drift=DriftState.CLEAN,
            )
            updated = self._set_entries_status(catalog, job, EntryStatus.UPLOADED, now)
            if session is not None and session.id is not None:
                current = catalog.uploads.get(int(session.id))
                if current is not None:
                    catalog.uploads.delete(
                        int(session.id), expected_revision=current.revision
                    )
            return updated

        updated = self._write(tx)
        job.checksum_level = level.value
        job.uploaded_bytes = job.size
        job.parts_done = len(job.plan.parts) if job.plan.mode == "multipart" else 1
        self._publish_entry_events(updated, now)
        self._finish(job, "succeeded")

    # -- progress / terminal ------------------------------------------
    def _emit_progress(self, job: UploadJob, *, force: bool = False) -> None:
        now = self._clock.monotonic()
        interval = job._progress_interval
        with job._lock:
            if (
                not force
                and job._last_progress_at is not None
                and now - job._last_progress_at < interval
            ):
                return
            last_at = job._last_sample_at
            last_bytes = job._last_sample_bytes
            if last_at is not None and now > last_at:
                instant = (job.uploaded_bytes - last_bytes) / (now - last_at)
                if instant >= 0:
                    job._bytes_per_sec = (
                        instant
                        if job._bytes_per_sec <= 0
                        else job._bytes_per_sec * 0.7 + instant * 0.3
                    )
            job._last_sample_at = now
            job._last_sample_bytes = job.uploaded_bytes
            job._last_progress_at = now
            event = JobProgress(
                job_id=job.id,
                entry_id=job.entry_id,
                key=job.key,
                uploaded_bytes=job.uploaded_bytes,
                total_bytes=job.size,
                part_states=tuple(job._part_states),
                bytes_per_sec=max(0.0, job._bytes_per_sec),
                class_a_estimate=job.class_a_estimate,
            )
        try:
            self._sink.on_progress(event)
        except Exception:  # pragma: no cover - progress is lossy by contract
            pass

    def _finish(
        self,
        job: UploadJob,
        outcome: str,
        error: ErrorInfo | None = None,
    ) -> None:
        with job._lock:
            if job._finished:
                return
            job._finished = True
            if outcome == "succeeded":
                job.state = UploadState.COMPLETED
            elif outcome == "canceled":
                job.state = UploadState.CANCELED
            else:
                job.state = UploadState.FAILED
            job.error = error
            job.updated_at = self._clock.now()
        if outcome == "failed":
            self._mark_entries_failed(job)
        self._emit_progress(job, force=True)
        event = JobFinished(
            job_id=job.id,
            entry_ids=tuple(job.entry_ids),
            outcome=outcome,  # type: ignore[arg-type]
            error_code=error.code if error is not None else None,
            error_detail=error.detail if error is not None else None,
            class_a_estimate=job.class_a_estimate,
        )
        try:
            self._sink.on_finished(event)
        except Exception:  # pragma: no cover - never let the last event mask the outcome
            pass

    def _mark_entries_failed(self, job: UploadJob) -> None:
        now = self._clock.now()

        def tx(catalog: CatalogSession) -> list[Any]:
            return self._set_entries_status(catalog, job, EntryStatus.FAILED, now)

        try:
            updated = self._write(tx)
        except Exception:  # pragma: no cover - diagnostics only
            return
        self._publish_entry_events(updated, now)
