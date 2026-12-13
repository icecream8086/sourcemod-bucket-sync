"""The narrow session seam between the Upload page and the publish use case.

The Upload controller must plan and start a publish batch without knowing how the
engine is built (S3 client, credentials, shared ``JobRegistry``).  This module
defines that seam as two structural Protocols, so:

* ``app.py`` (the only composition root) implements the factory around the real
  ``PublishService``/``UploadEngine``;
* the UI depends on :class:`UploadSessionFactory` only -- it never imports
  ``boto3`` or ``bucket_publisher.infrastructure`` (ARCHITECTURE section 4.1);
* tests fake the session with a handful of methods, no bucket and no thread.

Contract
--------
``plan(profile_id)``
    Blocking. Builds the deterministic :class:`~bucket_publisher.domain.models.PublishPlan`
    without touching the network (``PublishService.plan``).
``publish(profile_id, entry_ids=None)``
    Blocking. Runs one batch and returns
    :class:`~bucket_publisher.application.publish_service.PublishResult`;
    ``entry_ids`` pins the exact entries the user saw in the plan (``None``
    means "every eligible entry").  Blocking issues raise ``ValidationFailure``
    before a single byte is sent.
``cancel()``
    The **only** whole-batch method called from the GUI thread while ``publish``
    runs in a worker: it must be thread-safe (set an event, forward to
    ``UploadEngine.cancel``/``shutdown``).  Returning ``False`` means "this
    build cannot cancel a running batch yet" and the controller reports
    ``UPLOAD_CANCEL_UNSUPPORTED`` instead of pretending.  It is advisory: the
    batch observes the flag at its next part boundary.
``pause(job_id)`` / ``resume(job_id)`` / ``cancel_job(job_id)``
    Per-job cooperative controls, called from the GUI thread while ``publish``
    runs in a worker.  ``pause`` stops scheduling new parts (in-flight parts
    finish and are journalled), ``resume`` clears the pause flag without
    recomputing digests, ``cancel_job`` keeps the durable breakpoint.  All are
    advisory and may raise ``KeyError`` when the job is already gone.
``job_views()``
    A thread-safe, read-only snapshot of every live job as
    :class:`UploadJobView` -- the *only* job shape the view layer may see (no
    ``UploadJob``/engine object ever crosses this seam).  An adapter that
    cannot report job state may omit it; the controller then reports
    ``UPLOAD_CONTROL_UNSUPPORTED`` instead of inventing rows.
``close()``
    Releases the storage client; called exactly once per session, always --
    including when ``plan`` raised.

Data types are referenced under ``TYPE_CHECKING`` where a runtime import would
be heavy; :class:`UploadJobView` is defined here (with the state enum) so the
protocol is self-contained and Qt-free.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, Sequence, runtime_checkable

from .jobs import TERMINAL_STATES, UploadState

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..domain.models import PublishPlan
    from .publish_service import PublishResult


@dataclass(frozen=True, slots=True)
class UploadJobView:
    """Immutable projection of one upload job -- safe to render and to keep.

    It carries exactly what the Upload page shows: identity, the job state
    machine value, real byte counters, the stable error code (never a raw
    exception) and the checksum level the engine actually recorded.  Nothing
    here is derived by the UI, so a paused/failed row cannot be faked.
    """

    job_id: str
    key: str
    state: UploadState
    uploaded_bytes: int = 0
    size: int = 0
    error_code: str | None = None
    checksum_level: str = "none"
    mode: str = ""

    @property
    def is_terminal(self) -> bool:
        """True once a control button can no longer affect this job."""
        return self.state in TERMINAL_STATES


@runtime_checkable
class PublishSession(Protocol):
    """One planned/published batch, used from a worker thread."""

    def plan(self, profile_id: int) -> "PublishPlan":
        """Deterministic plan for the active profile (no network)."""

    def publish(
        self, profile_id: int, entry_ids: Sequence[int] | None = None
    ) -> "PublishResult":
        """Run the batch; blocking, called off the GUI thread."""

    def cancel(self) -> bool:
        """Ask the running batch to stop; thread-safe; ``False`` = unsupported."""

    def pause(self, job_id: str) -> None:
        """Ask one job to stop scheduling new parts (advisory)."""

    def resume(self, job_id: str) -> None:
        """Clear the pause flag of one job (advisory, keeps its breakpoint)."""

    def cancel_job(self, job_id: str) -> None:
        """Ask one job to stop; the durable breakpoint is kept (advisory)."""

    def job_views(self) -> tuple[UploadJobView, ...]:
        """Thread-safe snapshot of every live job for the view layer."""

    def close(self) -> None:
        """Release the storage client (idempotent, never raises in practice)."""


@runtime_checkable
class UploadSessionFactory(Protocol):
    """``app.py``'s composition-root callable: ``factory(profile_id)``."""

    def __call__(self, profile_id: int) -> PublishSession:
        """Build a session bound to one profile's bucket."""


__all__ = ["PublishSession", "UploadJobView", "UploadSessionFactory"]
