"""Upload job runtime objects and the process-wide job registry.

The engine owns the transfer itself; this module owns the *identity* of a job
and the "one running job per ``(profile, key)``" rule (UPLOAD-PIPELINE section 4,
ARCHITECTURE section 5.5).  It is pure Python: no Qt, no SDK, no sqlite.

``JobRegistry`` is the guard other use cases consult before mutating an entry or
switching buckets (``UPLOAD_IN_PROGRESS``); a job is registered when it starts
running and released when it reaches a terminal state.  The registry is
in-memory only: the durable journal is ``upload_sessions``/``upload_parts``.
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import Any

from ..domain.errors import ConflictError, ErrorInfo

UPLOAD_IN_PROGRESS = "UPLOAD_IN_PROGRESS"


class UploadState(StrEnum):
    """Job-level state machine (UPLOAD-PIPELINE section 4 / DOMAIN-MODEL section 3)."""

    PLANNED = "planned"
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    VERIFYING = "verifying"
    CANCELING = "canceling"
    CANCELED = "canceled"
    COMPLETED = "completed"
    FAILED = "failed"


TERMINAL_STATES = frozenset(
    {UploadState.CANCELED, UploadState.COMPLETED, UploadState.FAILED}
)


@dataclass(eq=False)
class UploadJob:
    """One upload of one ``(profile, key)``; shared by all entries of that key.

    ``plan`` is intentionally typed as ``Any`` to avoid a circular import with
    :mod:`bucket_publisher.application.upload_engine`; the engine fills it with
    a ``PartPlan``.

    The underscore fields are runtime control state (events/locks); they are
    excluded from ``repr`` so a paused job never looks like a thread dump.
    """

    profile_id: int
    key: str
    path: str
    size: int
    sha256: str
    entry_ids: tuple[int, ...] = ()
    content_type: str = "application/octet-stream"
    plan: Any = None
    state: UploadState = UploadState.PLANNED
    session_id: int | None = None
    upload_id: str | None = None
    uploaded_bytes: int = 0
    parts_done: int = 0
    attempt: int = 0
    class_a_estimate: int = 0
    checksum_level: str = "none"
    error: ErrorInfo | None = None
    created_at: datetime | None = None
    started_at: datetime | None = None
    updated_at: datetime | None = None
    file_mtime_ns: int = 0
    id: str = field(default_factory=lambda: uuid.uuid4().hex)

    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _pause_requested: bool = field(default=False, repr=False)
    _cancel_requested: bool = field(default=False, repr=False)
    _resume_event: threading.Event = field(default_factory=threading.Event, repr=False)
    _finished: bool = field(default=False, repr=False)
    _part_states: list[str] = field(default_factory=list, repr=False)
    _progress_interval: float = field(default=0.1, repr=False)
    _last_progress_at: float | None = field(default=None, repr=False)
    _last_sample_at: float | None = field(default=None, repr=False)
    _last_sample_bytes: int = field(default=0, repr=False)
    _bytes_per_sec: float = field(default=0.0, repr=False)
    _retries_total: int = field(default=0, repr=False)
    _consecutive_failures: int = field(default=0, repr=False)
    _rebuilds: int = field(default=0, repr=False)
    _checksum_disabled: bool = field(default=False, repr=False)
    _rebuild_requested: bool = field(default=False, repr=False)

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def entry_id(self) -> int:
        """First entry of the group (``JobProgress.entry_id``)."""
        return self.entry_ids[0] if self.entry_ids else 0

    def part_states(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._part_states)

    def mark_queued(self) -> None:
        if self.state is UploadState.PLANNED:
            self.state = UploadState.QUEUED


class JobRegistry:
    """Thread-safe map of live jobs + the single-running-job guard."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, UploadJob] = {}
        self._running: dict[tuple[int, str], str] = {}

    # -- job lifecycle -------------------------------------------------
    def add(self, job: UploadJob) -> UploadJob:
        with self._lock:
            self._jobs[job.id] = job
        return job

    def discard(self, job_id: str) -> None:
        with self._lock:
            job = self._jobs.pop(job_id, None)
            if job is not None:
                self._running.pop((job.profile_id, job.key), None)

    def get(self, job_id: str) -> UploadJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def jobs(self) -> tuple[UploadJob, ...]:
        with self._lock:
            return tuple(self._jobs.values())

    def clear_terminal(self) -> int:
        """Drop finished/canceled/failed jobs so a new batch starts clean.

        A ``PublishService`` may be reused for several batches; the Upload page
        should only see the current batch, never last batch's terminal rows.
        Running jobs are kept (the caller still checks ``assert_not_running``).
        """
        removed = 0
        with self._lock:
            for job_id, job in list(self._jobs.items()):
                if job.is_terminal and job_id not in self._running.values():
                    self._jobs.pop(job_id, None)
                    removed += 1
        return removed

    def begin(self, job: UploadJob) -> None:
        """Claim ``(profile, key)`` for ``job``; raise ``UPLOAD_IN_PROGRESS``."""
        key = (job.profile_id, job.key)
        with self._lock:
            current = self._running.get(key)
            if current is not None and current != job.id:
                raise ConflictError(
                    f"upload already running for key {job.key!r}",
                    code=UPLOAD_IN_PROGRESS,
                    entry_ids=tuple(job.entry_ids),
                )
            self._running[key] = job.id
            self._jobs[job.id] = job

    def end(self, job: UploadJob) -> None:
        with self._lock:
            if self._running.get((job.profile_id, job.key)) == job.id:
                self._running.pop((job.profile_id, job.key), None)

    # -- queries -------------------------------------------------------
    def running_job(self, profile_id: int, key: str) -> UploadJob | None:
        with self._lock:
            job_id = self._running.get((profile_id, key))
            return self._jobs.get(job_id) if job_id else None

    def is_running(self, profile_id: int, key: str) -> bool:
        with self._lock:
            return (profile_id, key) in self._running

    def has_running(self, profile_id: int) -> bool:
        with self._lock:
            return any(key[0] == profile_id for key in self._running)

    def running_keys(self, profile_id: int | None = None) -> tuple[tuple[int, str], ...]:
        with self._lock:
            return tuple(
                (profile_id_, key)
                for (profile_id_, key) in self._running
                if profile_id is None or profile_id_ == profile_id
            )

    def assert_not_running(
        self,
        profile_id: int,
        key: str,
        *,
        entry_ids: tuple[int, ...] = (),
    ) -> None:
        """Raise ``UPLOAD_IN_PROGRESS`` when this key is already uploading."""
        if self.is_running(profile_id, key):
            raise ConflictError(
                f"upload already running for key {key!r}",
                code=UPLOAD_IN_PROGRESS,
                entry_ids=entry_ids,
            )

    def snapshot(self, job_id: str) -> UploadJob | None:
        job = self.get(job_id)
        if job is None:
            return None
        with job._lock:  # noqa: SLF001 - intentional read of runtime fields
            return replace(job)
