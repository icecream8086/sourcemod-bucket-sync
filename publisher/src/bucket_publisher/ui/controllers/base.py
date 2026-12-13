"""Shared controller plumbing: GUI-thread lifecycle, tasks, error mapping.

A controller is a ``QObject`` created on the GUI thread (``MainWindow`` parents
it).  It never owns a ``QWidget``, never imports a backend and never runs slow
work inline: every call that could block is submitted through
:class:`~bucket_publisher.ui.tasks.TaskRunner`, whose callbacks are queued back
to the GUI thread.

Public signals inherited by every controller:

* ``errorOccurred(object)`` -- ``tuple[ValidationIssue, ...]``; a
  ``ValidationFailure``/``ConflictError`` keeps its own issues, any other domain
  error keeps its stable code (mapped in ``ui.models.issues``).
* ``busyChanged(bool)`` -- one aggregate flag for the page busy indicator.
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

from PySide6.QtCore import QObject, Signal

from ...domain.models import ValidationIssue
from ..models.issues import issues_from_exception
from ..tasks import TaskHandle, TaskRunner, resolve_runner

WorkCallable = Callable[[], Any]


class UiError(Exception):
    """A UI-level failure that is not a domain error (e.g. no active profile).

    Carries a stable ``code`` so the view can translate it exactly like a
    domain issue; the message is diagnostic only and never shown verbatim.
    """

    def __init__(self, message: str = "", *, code: str = "ERROR_UNKNOWN") -> None:
        super().__init__(message or code)
        self.code = code


class ControllerBase(QObject):
    """Common lifecycle: runner injection, pending accounting, error signals."""

    errorOccurred = Signal(object)
    busyChanged = Signal(bool)

    def __init__(
        self,
        translator: object | None = None,
        runner: TaskRunner | None = None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._translator = translator
        self._runner = resolve_runner(runner)
        self._pending = 0

    # -- introspection -----------------------------------------------------
    @property
    def translator(self) -> object | None:
        return self._translator

    @property
    def runner(self) -> TaskRunner:
        return self._runner

    @property
    def pending(self) -> int:
        return self._pending

    def is_busy(self) -> bool:
        return self._pending > 0

    # -- task plumbing -----------------------------------------------------
    def _submit(
        self,
        work: WorkCallable,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> TaskHandle:
        """Run ``work`` off the GUI thread; callbacks run back on the GUI thread."""
        self._pending += 1
        if self._pending == 1:
            self.busyChanged.emit(True)

        def finished_ok(result: Any) -> None:
            self._pending = max(0, self._pending - 1)
            try:
                if on_done is not None:
                    on_done(result)
            finally:
                self._after_settle()

        def finished_error(exc: BaseException) -> None:
            self._pending = max(0, self._pending - 1)
            try:
                if on_error is not None:
                    on_error(exc)
                else:
                    self._emit_error(exc)
            finally:
                self._after_settle()

        return self._runner.submit(work, on_done=finished_ok, on_error=finished_error)

    def _after_settle(self) -> None:
        if self._pending == 0:
            self.busyChanged.emit(False)

    def _emit_error(self, exc: BaseException) -> None:
        self.emit_issues(issues_from_exception(exc))

    def emit_issues(self, issues: Sequence[ValidationIssue]) -> None:
        """Publish a translation-ready issue list (never raises)."""
        self.errorOccurred.emit(tuple(issues))


__all__ = ["ControllerBase", "UiError"]
