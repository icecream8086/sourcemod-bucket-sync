"""``UploadController``: Upload-page intent -> publish use case -> Qt signals.

Owns the page contract (task-9, UI-LAYER sections 4/5) while staying strictly on
the Controller side of the MVC line (ARCHITECTURE section 4.1):

* the bucket client is never built here: the composition root injects an
  :class:`~bucket_publisher.application.publish_session.UploadSessionFactory`,
  and this module imports neither ``boto3`` nor ``infrastructure``;
* nothing blocks the GUI thread: ``plan``/``publish`` run through
  :class:`~bucket_publisher.ui.tasks.TaskRunner`, whose callbacks return on
  T-main (``ControllerBase._submit``);
* no widget, no SQL, no formatting: results travel as the Model's own
  ``PublishPlan`` / ``PublishResult`` snapshots and the view renders them.

Signals (all emitted on the GUI thread):

``planReady(PublishPlan)``
    A plan (possibly ``blocking``) is available; the page renders it.
``planCleared()``
    The last plan is no longer valid (a replan failed, e.g. the profile was
    deleted): the page drops its rows instead of showing a stale batch.
``progress(JobProgress)``
    A *real* engine frame forwarded from the application event stream.  Frames
    are only forwarded while a batch is running and are never synthesised: when
    no ``event_source`` is injected the page simply shows no live counters.
``finished(PublishResult)``
    The batch reached a terminal state (``canceled`` included).
``failed(str)``
    The batch failed; the payload is the first stable error code.  The detailed,
    translation-ready issues also arrive through ``errorOccurred``.
``cancelRequested(bool)``
    ``cancel()`` was forwarded to the running session; ``False`` means the
    adapter cannot cancel yet and the page must say so.
``jobsChanged(tuple[UploadJobView, ...])``
    A *real* per-job snapshot read from ``PublishSession.job_views()``.  It is
    requested when the event pump delivers ``JobProgress``/``JobFinished`` and
    served by one throttled timer (``JOB_REFRESH_INTERVAL_MS`` = 500 ms, i.e.
    at most 2 Hz) while a batch runs -- never a busy loop, never a synthetic
    progress value.
``errorOccurred(tuple[ValidationIssue, ...])`` / ``busyChanged(bool)``
    Inherited from :class:`ControllerBase`.  Per-job control failures carry the
    stable ``UPLOAD_*`` codes below.

Per-job control (``pause``/``resume``/``cancel_job``) is cooperative: each
command is a small worker call to the session, never a thread kill, and the
engine decides at its next part boundary.  The page only enables a control from
the state it was last told, so a terminal job can never be "cancelled" again.
"""

from __future__ import annotations

import threading
from typing import Any, Sequence

from PySide6.QtCore import QObject, QTimer, Signal

from ...application.publish_session import (
    PublishSession,
    UploadJobView,
    UploadSessionFactory,
)
from ...domain.events import JobFinished, JobProgress
from ...domain.models import PlanAction, PublishPlan
from ...domain.validation import make_issue
from ..models.issues import issues_from_exception
from .base import ControllerBase, UiError

#: Stable code: the injected adapter cannot cancel an in-flight batch yet.
UPLOAD_CANCEL_UNSUPPORTED = "UPLOAD_CANCEL_UNSUPPORTED"

#: Stable code: the injected adapter cannot pause/resume/cancel one job yet.
UPLOAD_CONTROL_UNSUPPORTED = "UPLOAD_CONTROL_UNSUPPORTED"

#: Stable code: the engine no longer knows this job id (batch moved on).
UPLOAD_JOB_UNKNOWN = "UPLOAD_JOB_UNKNOWN"

#: At most 2 Hz: one throttled snapshot request while a batch is running.
JOB_REFRESH_INTERVAL_MS = 500

#: Fallback code when a failure carries no issue at all.
_ERROR_UNKNOWN = "ERROR_UNKNOWN"


def _close_quietly(session: PublishSession) -> None:
    """Release the client without masking a result or an earlier error."""
    try:
        session.close()
    except Exception:  # noqa: BLE001 - cleanup must never change the outcome
        pass


class UploadController(ControllerBase):
    """Bridge between the Upload page and one publish batch at a time."""

    planReady = Signal(object)
    planCleared = Signal()
    progress = Signal(object)
    finished = Signal(object)
    failed = Signal(str)
    cancelRequested = Signal(bool)
    jobsChanged = Signal(object)

    def __init__(
        self,
        factory: UploadSessionFactory,
        catalog_service: Any,
        translator: object | None = None,
        runner: Any | None = None,
        parent: QObject | None = None,
        *,
        profile_id: int | None = None,
        event_source: QObject | None = None,
    ) -> None:
        super().__init__(translator, runner, parent)
        self._factory = factory
        self._catalog = catalog_service
        self._profile_id = profile_id
        self._plan_serial = 0
        self._plan: PublishPlan | None = None
        self._running = False
        self._lock = threading.Lock()
        self._session: PublishSession | None = None
        self._job_dirty = False
        self._job_refresh_pending = False
        self._job_timer = QTimer(self)
        self._job_timer.setObjectName("uploadJobRefreshTimer")
        self._job_timer.setInterval(JOB_REFRESH_INTERVAL_MS)
        self._job_timer.timeout.connect(self._on_job_refresh_tick)
        if event_source is not None:
            signal = getattr(event_source, "eventReceived", None)
            if signal is not None:
                # Real application events (JobProgress/JobFinished) arrive on T-main.
                signal.connect(self._on_app_event)

    # -- state -------------------------------------------------------------
    @property
    def plan(self) -> PublishPlan | None:
        """The last plan the page is rendering (``None`` before the first one)."""
        return self._plan

    @property
    def is_running(self) -> bool:
        """True between ``start()`` and its ``finished``/``failed`` signal."""
        return self._running

    @property
    def profile_id(self) -> int | None:
        """Explicitly pinned profile (``None`` = follow the active profile)."""
        return self._profile_id

    def set_profile(self, profile_id: int | None) -> None:
        """Pin (or unpin with ``None``) the profile and replan."""
        self._profile_id = None if profile_id is None else int(profile_id)
        self.refresh()

    # -- profile resolution (always inside the worker) ---------------------
    def _active_profile_id(self) -> int | None:
        if self._profile_id is not None:
            return int(self._profile_id)
        profile = self._catalog.active_profile()
        if profile is None or profile.id is None:
            return None
        return int(profile.id)

    def _require_profile_id(self) -> int:
        profile_id = self._active_profile_id()
        if profile_id is None:
            raise UiError("no active bucket profile", code="PROFILE_REQUIRED")
        return profile_id

    # -- planning ----------------------------------------------------------
    def refresh(self) -> None:
        """Plan the next batch off the GUI thread (``planReady``/``errorOccurred``)."""
        self._plan_serial += 1
        token = self._plan_serial

        def work() -> tuple[int, PublishPlan]:
            profile_id = self._require_profile_id()
            session = self._factory(int(profile_id))
            try:
                return token, session.plan(int(profile_id))
            finally:
                _close_quietly(session)

        self._submit(work, on_done=self._on_planned, on_error=self._on_plan_failed)

    def _on_planned(self, payload: tuple[int, PublishPlan]) -> None:
        token, plan = payload
        if token != self._plan_serial:
            return  # a newer refresh already answered; drop the stale plan
        self._plan = plan
        self.planReady.emit(plan)

    def _on_plan_failed(self, exc: BaseException) -> None:
        self._plan = None
        self.planCleared.emit()
        self._emit_error(exc)

    # -- execution ---------------------------------------------------------
    def start(self, entry_ids: Sequence[int] | None = None) -> None:
        """Run the batch off the GUI thread (one batch at a time).

        ``entry_ids`` pins the exact entries the user saw; when omitted the
        upload items of the current plan are used, and without a plan the
        service selects every eligible entry.
        """
        if self._running:
            return
        self._running = True
        self._job_dirty = False
        self._job_refresh_pending = False
        pinned = self._pinned_entry_ids(entry_ids)

        def work() -> Any:
            profile_id = self._require_profile_id()
            session = self._factory(int(profile_id))
            with self._lock:
                self._session = session
            try:
                return session.publish(int(profile_id), pinned)
            finally:
                with self._lock:
                    self._session = None
                _close_quietly(session)

        self._submit(work, on_done=self._on_published, on_error=self._on_publish_failed)
        self._job_timer.start()

    def _pinned_entry_ids(
        self, entry_ids: Sequence[int] | None
    ) -> tuple[int, ...] | None:
        if entry_ids:
            return tuple(int(entry_id) for entry_id in entry_ids)
        plan = self._plan
        if plan is None:
            return None
        pinned = tuple(
            entry_id
            for item in plan.items
            if item.action is PlanAction.UPLOAD
            for entry_id in item.entry_ids
        )
        return pinned or None

    def _on_published(self, result: Any) -> None:
        self._running = False
        self._stop_job_refresh()
        plan = getattr(result, "plan", None)
        if plan is not None:
            self._plan = plan
        self.finished.emit(result)

    def _on_publish_failed(self, exc: BaseException) -> None:
        self._running = False
        self._stop_job_refresh()
        issues = issues_from_exception(exc)
        self.emit_issues(issues)
        self.failed.emit(issues[0].code if issues else _ERROR_UNKNOWN)

    # -- cancellation ------------------------------------------------------
    def cancel(self) -> None:
        """Forward a cooperative cancel to the running session, if any."""
        with self._lock:
            session = self._session
        if session is None or not self._running:
            return
        try:
            accepted = bool(session.cancel())
        except Exception:  # noqa: BLE001 - a broken adapter means "unsupported"
            accepted = False
        self.cancelRequested.emit(accepted)
        if not accepted:
            self.emit_issues((make_issue(UPLOAD_CANCEL_UNSUPPORTED),))

    # -- per-job control / snapshots ---------------------------------------
    def pause(self, job_id: str) -> None:
        """Ask one running job to pause at its next part boundary."""
        self._control_job("pause", job_id)

    def resume(self, job_id: str) -> None:
        """Clear one paused job's flag (the breakpoint is kept)."""
        self._control_job("resume", job_id)

    def cancel_job(self, job_id: str) -> None:
        """Ask one job to stop, keeping its durable breakpoint."""
        self._control_job("cancel_job", job_id)

    def refresh_jobs(self) -> None:
        """Read one real ``job_views()`` snapshot (one request in flight)."""
        if self._job_refresh_pending:
            return
        with self._lock:
            session = self._session
        if session is None or not self._running:
            return
        self._job_refresh_pending = True

        def work() -> tuple[UploadJobView, ...]:
            reader = getattr(session, "job_views", None)
            if reader is None:
                raise UiError(
                    "this session cannot report job state",
                    code=UPLOAD_CONTROL_UNSUPPORTED,
                )
            return tuple(reader())

        self._submit(work, on_done=self._on_jobs_changed, on_error=self._on_jobs_failed)

    def _control_job(self, method_name: str, job_id: str) -> None:
        job_id = str(job_id or "")
        with self._lock:
            session = self._session
        if session is None or not self._running or not job_id:
            return
        self._job_dirty = True

        def work() -> tuple[UploadJobView, ...]:
            handler = getattr(session, method_name, None)
            if handler is None:
                raise UiError(
                    f"this session cannot {method_name} a job",
                    code=UPLOAD_CONTROL_UNSUPPORTED,
                )
            handler(job_id)
            reader = getattr(session, "job_views", None)
            return () if reader is None else tuple(reader())

        self._submit(work, on_done=self._on_control_done, on_error=self._on_control_failed)

    def _on_jobs_changed(self, views: tuple[UploadJobView, ...]) -> None:
        self._job_refresh_pending = False
        if not self._running:
            return  # a late snapshot must never overwrite the terminal result
        self.jobsChanged.emit(tuple(views))

    def _on_jobs_failed(self, exc: BaseException) -> None:
        self._job_refresh_pending = False
        # Without job state the page cannot enable any control; stop asking and
        # say so once instead of repeating the failure every tick.
        self._stop_job_refresh()
        if not self._running:
            return
        self._emit_error(exc)

    def _on_control_done(self, views: tuple[UploadJobView, ...]) -> None:
        if not self._running:
            return
        if views:
            self.jobsChanged.emit(tuple(views))

    def _on_control_failed(self, exc: BaseException) -> None:
        if not self._running:
            return  # the batch already ended; a late control error is noise
        if isinstance(exc, KeyError):
            self.emit_issues((make_issue(UPLOAD_JOB_UNKNOWN),))
            return
        self._emit_error(exc)

    # -- throttled snapshot timer ------------------------------------------
    def _on_job_refresh_tick(self) -> None:
        if not self._running:
            self._stop_job_refresh()
            return
        if not self._job_dirty:
            return
        self._job_dirty = False
        self.refresh_jobs()

    def _stop_job_refresh(self) -> None:
        self._job_dirty = False
        self._job_refresh_pending = False
        if self._job_timer.isActive():
            self._job_timer.stop()

    # -- application events ------------------------------------------------
    def _on_app_event(self, event: object) -> None:
        """Forward *real* ``JobProgress`` frames and mark a snapshot due."""
        if not self._running:
            return
        if isinstance(event, JobProgress):
            self.progress.emit(event)
            self._job_dirty = True
        elif isinstance(event, JobFinished):
            self._job_dirty = True


__all__ = [
    "JOB_REFRESH_INTERVAL_MS",
    "UPLOAD_CANCEL_UNSUPPORTED",
    "UPLOAD_CONTROL_UNSUPPORTED",
    "UPLOAD_JOB_UNKNOWN",
    "UploadController",
]
