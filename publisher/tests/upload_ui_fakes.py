"""Fakes for the Upload page tests (task-9).

Two kinds of stand-ins, matching the MVC seams:

* :class:`FakeUploadController` -- signal-compatible ``QObject`` for the *view*
  tests, so the widget contract is asserted without any service or thread;
* :class:`FakePublishSession` / :class:`FakeUploadSessionFactory` -- structural
  doubles for ``application.publish_session`` so the *controller* tests run the
  real ``TaskRunner`` against a fake session, never against S3.

Builders (``make_plan`` / ``make_job`` / ``make_result``) use the real domain and
application types, so a view bug that reads the wrong field still fails.

Pure test code: no widgets, no I/O, no sleeps.
"""

from __future__ import annotations

import threading
from typing import Any, Iterable, Sequence

from PySide6.QtCore import QObject, Signal

from bucket_publisher.application.jobs import UploadJob, UploadState
from bucket_publisher.application.publish_service import PublishResult
from bucket_publisher.application.publish_session import UploadJobView
from bucket_publisher.domain.models import (
    PlanAction,
    PlanItem,
    PublishPlan,
    Severity,
    ValidationIssue,
)

SHA = "a" * 64


# --------------------------------------------------------------------------- #
# builders
# --------------------------------------------------------------------------- #
def make_plan(
    *,
    profile_id: int = 1,
    upload: Sequence[str] = ("maps/a.bsp",),
    skip: Sequence[str] = (),
    excluded: Sequence[str] = (),
    issues: Sequence[ValidationIssue] = (),
    blocking: bool | None = None,
    size: int = 4096,
) -> PublishPlan:
    """A deterministic ``PublishPlan`` with one item per key."""
    items: list[PlanItem] = []
    next_entry_id = 1
    totals = {
        "entry_count": 0,
        "upload_count": 0,
        "skip_count": 0,
        "excluded_count": 0,
        "total_bytes": 0,
        "unknown_size_count": 0,
        "class_a_estimate": 0,
    }
    for keys, action in (
        (upload, PlanAction.UPLOAD),
        (skip, PlanAction.SKIP_CACHED),
        (excluded, PlanAction.EXCLUDED),
    ):
        for key in keys:
            entry_id = next_entry_id
            next_entry_id += 1
            items.append(
                PlanItem(
                    entry_id=entry_id,
                    entry_ids=(entry_id,),
                    key=key,
                    dest=key,
                    action=action,
                    size=size,
                    sha256=SHA,
                    parts=1,
                    class_a_estimate=1,
                )
            )
            totals["entry_count"] += 1
            if action is PlanAction.UPLOAD:
                totals["upload_count"] += 1
                totals["total_bytes"] += size
                totals["class_a_estimate"] += 1
            elif action is PlanAction.SKIP_CACHED:
                totals["skip_count"] += 1
            else:
                totals["excluded_count"] += 1
    if blocking is None:
        blocking = any(issue.severity is Severity.ERROR for issue in issues)
    return PublishPlan(
        profile_id=profile_id,
        items=tuple(items),
        totals=totals,
        issues=tuple(issues),
        blocking=bool(blocking),
    )


def make_job(
    key: str = "maps/a.bsp",
    *,
    state: UploadState = UploadState.COMPLETED,
    entry_id: int = 1,
    size: int = 4096,
    uploaded_bytes: int | None = None,
    error: Any | None = None,
) -> UploadJob:
    """One ``UploadJob`` snapshot in ``state`` (fields the view renders)."""
    return UploadJob(
        profile_id=1,
        key=key,
        path=f"C:/maps/{key.rsplit('/', 1)[-1]}",
        size=size,
        sha256=SHA,
        entry_ids=(entry_id,),
        state=state,
        uploaded_bytes=size if uploaded_bytes is None else uploaded_bytes,
        error=error,
        class_a_estimate=1,
    )


def make_job_view(
    key: str = "maps/a.bsp",
    *,
    job_id: str = "job-1",
    state: UploadState = UploadState.RUNNING,
    size: int = 4096,
    uploaded_bytes: int = 0,
    error_code: str | None = None,
    checksum_level: str = "none",
) -> UploadJobView:
    """One ``UploadJobView`` as the session protocol would report it."""
    return UploadJobView(
        job_id=job_id,
        key=key,
        state=state,
        uploaded_bytes=uploaded_bytes,
        size=size,
        error_code=error_code,
        checksum_level=checksum_level,
    )


def make_result(
    *,
    plan: PublishPlan | None = None,
    jobs: Iterable[UploadJob] = (),
    canceled: bool = False,
) -> PublishResult:
    """A ``PublishResult`` over ``jobs`` (empty plan when not supplied)."""
    return PublishResult(
        plan=plan if plan is not None else make_plan(upload=()),
        jobs=tuple(jobs),
        canceled=canceled,
    )


# --------------------------------------------------------------------------- #
# view fake
# --------------------------------------------------------------------------- #
class FakeUploadController(QObject):
    """Signal-compatible stand-in for ``UploadController`` (view tests)."""

    planReady = Signal(object)
    planCleared = Signal()
    progress = Signal(object)
    finished = Signal(object)
    failed = Signal(str)
    cancelRequested = Signal(bool)
    jobsChanged = Signal(object)
    errorOccurred = Signal(object)
    busyChanged = Signal(bool)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    def calls_named(
        self, name: str
    ) -> list[tuple[str, tuple[Any, ...], dict[str, Any]]]:
        return [call for call in self.calls if call[0] == name]

    def refresh(self) -> None:
        self._record("refresh")

    def start(self) -> None:
        self._record("start")

    def cancel(self) -> None:
        self._record("cancel")

    def pause(self, job_id: str) -> None:
        self._record("pause", job_id)

    def resume(self, job_id: str) -> None:
        self._record("resume", job_id)

    def cancel_job(self, job_id: str) -> None:
        self._record("cancel_job", job_id)

    def refresh_jobs(self) -> None:
        self._record("refresh_jobs")


# --------------------------------------------------------------------------- #
# controller fakes (structural doubles for the session Protocol)
# --------------------------------------------------------------------------- #
class FakePublishSession:
    """A ``PublishSession`` that records calls and can block on a gate."""

    def __init__(
        self,
        *,
        plan: PublishPlan | None = None,
        result: PublishResult | None = None,
        plan_error: BaseException | None = None,
        publish_error: BaseException | None = None,
        cancel_result: bool = True,
        publish_gate: threading.Event | None = None,
        job_views: Sequence[UploadJobView] = (),
        control_error: BaseException | None = None,
    ) -> None:
        self._plan = plan if plan is not None else make_plan()
        self._result = result if result is not None else make_result()
        self._plan_error = plan_error
        self._publish_error = publish_error
        self._cancel_result = cancel_result
        self._publish_gate = publish_gate
        self._job_views = tuple(job_views)
        self._control_error = control_error
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.closed = 0
        self.publish_started = threading.Event()
        self.cancel_called = threading.Event()

    # -- protocol ----------------------------------------------------------
    def plan(self, profile_id: int) -> PublishPlan:
        self.calls.append(("plan", (profile_id,)))
        if self._plan_error is not None:
            raise self._plan_error
        return self._plan

    def publish(
        self, profile_id: int, entry_ids: Sequence[int] | None = None
    ) -> PublishResult:
        pinned = None if entry_ids is None else tuple(int(value) for value in entry_ids)
        self.calls.append(("publish", (profile_id, pinned)))
        self.publish_started.set()
        if self._publish_gate is not None:
            self._publish_gate.wait(10)
        if self._publish_error is not None:
            raise self._publish_error
        return self._result

    def cancel(self) -> bool:
        self.calls.append(("cancel", ()))
        self.cancel_called.set()
        return self._cancel_result

    def pause(self, job_id: str) -> None:
        self.calls.append(("pause", (job_id,)))
        if self._control_error is not None:
            raise self._control_error

    def resume(self, job_id: str) -> None:
        self.calls.append(("resume", (job_id,)))
        if self._control_error is not None:
            raise self._control_error

    def cancel_job(self, job_id: str) -> None:
        self.calls.append(("cancel_job", (job_id,)))
        if self._control_error is not None:
            raise self._control_error

    def job_views(self) -> tuple[UploadJobView, ...]:
        self.calls.append(("job_views", ()))
        return self._job_views

    def close(self) -> None:
        self.calls.append(("close", ()))
        self.closed += 1

    # -- helpers -----------------------------------------------------------
    def call_names(self) -> list[str]:
        return [name for name, _args in self.calls]


class FakeUploadSessionFactory:
    """``UploadSessionFactory`` returning a fresh :class:`FakePublishSession`."""

    def __init__(self, **session_kwargs: Any) -> None:
        self._session_kwargs = session_kwargs
        self.sessions: list[FakePublishSession] = []
        self.profile_ids: list[int] = []

    def __call__(self, profile_id: int) -> FakePublishSession:
        self.profile_ids.append(int(profile_id))
        session = FakePublishSession(**self._session_kwargs)
        self.sessions.append(session)
        return session

    @property
    def last(self) -> FakePublishSession:
        return self.sessions[-1]

    @property
    def calls(self) -> list[tuple[str, tuple[Any, ...]]]:
        return [call for session in self.sessions for call in session.calls]


class FakeEventSource(QObject):
    """The slice of ``EventPump`` the controller subscribes to."""

    eventReceived = Signal(object)


def publish_progress(
    key: str = "maps/a.bsp",
    *,
    uploaded: int = 1024,
    total: int = 4096,
    job_id: str = "job-1",
):
    """A real ``JobProgress`` frame for the view/controller progress tests."""
    from bucket_publisher.domain.events import JobProgress

    return JobProgress(
        job_id=job_id,
        entry_id=1,
        key=key,
        uploaded_bytes=uploaded,
        total_bytes=total,
        part_states=("uploaded",),
        bytes_per_sec=1024.0,
    )


__all__ = [
    "FakeEventSource",
    "FakePublishSession",
    "FakeUploadController",
    "FakeUploadSessionFactory",
    "make_job",
    "make_job_view",
    "make_plan",
    "make_result",
    "publish_progress",
]
