"""``TaskRunner``: the only way the UI runs slow work off the GUI thread.

UI-LAYER section 5: one ``QThreadPool`` (``maxThreadCount = 2``) owns every
"use-case call + callback" pair.  A worker never touches a ``QWidget``; the
result travels back as a Qt signal that is connected *queued* to the runner,
which lives on the GUI thread, so the callbacks always execute on T-main.

Design notes
------------
* ``TaskHandle`` is a ``QObject`` created on T-main.  Its ``settled`` signal is
  emitted from the worker thread and explicitly connected with
  ``Qt.ConnectionType.QueuedConnection`` to :meth:`TaskRunner._dispatch`, so a
  plain Python callback cannot accidentally run in the worker thread.
* A callback receives a payload (result or exception), never the handle: the
  handle schedules itself for deletion once dispatched.
* ``QThreadPool.globalInstance()`` is deliberately not used (Qt reuses it
  internally, which would starve the upload workers).
* Cancellation is cooperative: :meth:`TaskHandle.cancel` only sets an event; a
  long use case checks :meth:`TaskHandle.is_cancelled` at its own boundaries.

Qt only; no domain/application imports.
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal

logger = logging.getLogger(__name__)

DEFAULT_MAX_THREADS = 2

OUTCOME_RUNNING = "running"
OUTCOME_DONE = "done"
OUTCOME_FAILED = "failed"
OUTCOME_CANCELLED = "cancelled"

DoneCallback = Callable[[Any], None]
ErrorCallback = Callable[[BaseException], None]
CancelledCallback = Callable[[], None]


class TaskHandle(QObject):
    """One submitted callable: cancellation flag plus the worker outcome."""

    settled = Signal()
    cancelled = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cancel = threading.Event()
        self._outcome = OUTCOME_RUNNING
        self._result: Any = None
        self._error: BaseException | None = None
        self._done_callback: DoneCallback | None = None
        self._error_callback: ErrorCallback | None = None
        self._cancelled_callback: CancelledCallback | None = None

    # -- state -------------------------------------------------------------
    def cancel(self) -> None:
        """Ask the worker to stop at its next boundary (never pre-empts)."""
        self._cancel.set()

    def is_cancelled(self) -> bool:
        return self._cancel.is_set()

    @property
    def outcome(self) -> str:
        return self._outcome

    @property
    def result(self) -> Any:
        return self._result

    @property
    def error(self) -> BaseException | None:
        return self._error

    def is_settled(self) -> bool:
        return self._outcome != OUTCOME_RUNNING

    # -- worker-side settlement (called from the worker thread) ------------
    def _finish_done(self, result: Any) -> None:
        self._outcome = OUTCOME_DONE
        self._result = result
        self.settled.emit()

    def _finish_failed(self, error: BaseException) -> None:
        self._outcome = OUTCOME_FAILED
        self._error = error
        self.settled.emit()

    def _finish_cancelled(self) -> None:
        self._outcome = OUTCOME_CANCELLED
        self.cancelled.emit()
        self.settled.emit()

    # -- GUI-thread dispatch (called by TaskRunner._dispatch) --------------
    def _attach_callbacks(
        self,
        on_done: DoneCallback | None,
        on_error: ErrorCallback | None,
        on_cancelled: CancelledCallback | None,
    ) -> None:
        self._done_callback = on_done
        self._error_callback = on_error
        self._cancelled_callback = on_cancelled

    def _invoke(self) -> None:
        """Run the matching callback; always called on the GUI thread."""
        try:
            if self._outcome == OUTCOME_DONE:
                if self._done_callback is not None:
                    self._done_callback(self._result)
            elif self._outcome == OUTCOME_FAILED:
                if self._error_callback is not None:
                    self._error_callback(self._error)  # type: ignore[arg-type]
            elif self._cancelled_callback is not None:
                self._cancelled_callback()
        except Exception:  # pragma: no cover - a broken callback must not crash
            logger.exception("task callback failed")
        finally:
            self.deleteLater()


class _Task(QRunnable):
    """``QRunnable`` wrapper: boxes the exception, never touches Qt widgets."""

    def __init__(self, fn: Callable[[], Any], handle: TaskHandle) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._fn = fn
        self._handle = handle

    def run(self) -> None:  # noqa: D401 - Qt entry point
        handle = self._handle
        if handle.is_cancelled():
            handle._finish_cancelled()
            return
        try:
            result = self._fn()
        except BaseException as exc:  # noqa: BLE001 - boxed for the GUI thread
            handle._finish_failed(exc)
            return
        handle._finish_done(result)


class TaskRunner(QObject):
    """A single dedicated ``QThreadPool`` with queued results back to T-main."""

    busyChanged = Signal(bool)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        max_threads: int = DEFAULT_MAX_THREADS,
        object_name: str = "taskRunner",
    ) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(max(1, int(max_threads)))
        self._pool.setObjectName(f"{object_name}Pool")
        self._pending = 0

    # -- introspection -----------------------------------------------------
    @property
    def max_thread_count(self) -> int:
        return self._pool.maxThreadCount()

    @property
    def pending(self) -> int:
        """Submitted tasks that have not been dispatched yet."""
        return self._pending

    def active_thread_count(self) -> int:
        return self._pool.activeThreadCount()

    # -- API ---------------------------------------------------------------
    def submit(
        self,
        fn: Callable[[], Any],
        on_done: DoneCallback | None = None,
        on_error: ErrorCallback | None = None,
        *,
        on_cancelled: CancelledCallback | None = None,
    ) -> TaskHandle:
        """Run ``fn`` in the pool; callbacks run on the GUI thread."""
        handle = TaskHandle(self)
        handle._attach_callbacks(on_done, on_error, on_cancelled)
        handle.settled.connect(
            self._dispatch, Qt.ConnectionType.QueuedConnection
        )
        self._pending += 1
        if self._pending == 1:
            self.busyChanged.emit(True)
        self._pool.start(_Task(fn, handle))
        return handle

    def wait_for_done(self, timeout_ms: int = 5000) -> bool:
        """Block until the pool is idle (shutdown/tests); ``True`` = idle."""
        return bool(self._pool.waitForDone(int(timeout_ms)))

    def shutdown(self, wait_ms: int = 0) -> bool:
        """Drop queued work and optionally wait for running tasks.

        The GUI shutdown path uses ``wait_ms=0``: a stuck network task must not
        keep the whole app alive or make the close button look frozen.
        """
        self._pool.clear()
        if wait_ms <= 0:
            return self._pool.activeThreadCount() == 0
        return bool(self._pool.waitForDone(int(wait_ms)))

    # -- internals ---------------------------------------------------------
    def _dispatch(self) -> None:
        handle = self.sender()
        if not isinstance(handle, TaskHandle):  # pragma: no cover - defensive
            return
        self._pending = max(0, self._pending - 1)
        try:
            handle._invoke()
        finally:
            if self._pending == 0:
                self.busyChanged.emit(False)


_shared: TaskRunner | None = None


def shared_runner() -> TaskRunner:
    """The process-wide runner (created lazily on the GUI thread)."""
    global _shared
    if _shared is None:
        _shared = TaskRunner(object_name="sharedTaskRunner")
    return _shared


def resolve_runner(runner: TaskRunner | None) -> TaskRunner:
    """``runner`` when injected, else the shared instance."""
    return runner if runner is not None else shared_runner()


def reset_shared_runner() -> None:
    """Test helper: drop the shared runner after waiting for its pool."""
    global _shared
    if _shared is not None:
        _shared.wait_for_done(2000)
        _shared.deleteLater()
        _shared = None


__all__ = [
    "DEFAULT_MAX_THREADS",
    "OUTCOME_CANCELLED",
    "OUTCOME_DONE",
    "OUTCOME_FAILED",
    "OUTCOME_RUNNING",
    "TaskHandle",
    "TaskRunner",
    "reset_shared_runner",
    "resolve_runner",
    "shared_runner",
]