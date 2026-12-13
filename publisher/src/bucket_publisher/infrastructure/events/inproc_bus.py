"""In-process, thread-safe ``EventBus`` implementation.

Design (ADR-017):

* ``publish`` only enqueues - it never calls a handler, so a worker thread can
  publish without touching Qt or user code.
* ``drain(handler)`` is called from the UI thread (by ``ui.EventPump``); it pops
  a bounded batch, dispatches to type subscribers and then calls the optional
  raw sink (the pump's Qt signal bridge).
* Subscriber tables are guarded by a lock; handler exceptions are logged and
  swallowed because a leaking exception in a Qt slot reaches ``qFatal``.
"""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass
from typing import Any

from ...ports.events import EventHandler

logger = logging.getLogger(__name__)

_WILDCARD: type[Any] = object


@dataclass(frozen=True, slots=True)
class _Registration:
    kind: type[Any] | object
    handler: EventHandler


class _Subscription:
    """Cancellable handle; safe to cancel twice."""

    __slots__ = ("_bus", "_registration")

    def __init__(self, bus: "InprocEventBus", registration: _Registration) -> None:
        self._bus = bus
        self._registration = registration

    def cancel(self) -> None:
        self._bus._remove(self._registration)

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return f"<Subscription {self._registration.kind.__name__}>"


class InprocEventBus:
    """``queue.Queue`` + a small subscription table."""

    def __init__(self) -> None:
        self._queue: queue.Queue[object] = queue.Queue()
        self._lock = threading.RLock()
        self._handlers: dict[type[Any] | object, list[_Registration]] = {}
        self._published = 0

    # -- EventBus protocol -------------------------------------------------
    def publish(self, event: object) -> None:
        """Enqueue an event. Safe from any thread."""
        with self._lock:
            self._published += 1
        self._queue.put(event)

    def subscribe(self, kind: type[Any] | object, handler: EventHandler) -> _Subscription:
        """Register ``handler`` for ``kind`` (``object`` = every event)."""
        if not callable(handler):
            raise TypeError("handler must be callable")
        registration = _Registration(kind, handler)
        with self._lock:
            self._handlers.setdefault(kind, []).append(registration)
        return _Subscription(self, registration)

    # -- pump API ----------------------------------------------------------
    def drain(self, handler: EventHandler | None = None, *, limit: int = 64) -> int:
        """Deliver up to ``limit`` queued events on the calling thread.

        Returns the number of events delivered. ``handler`` is an optional raw
        sink that sees every event *after* the type subscribers.
        """
        if limit <= 0:
            return 0
        events: list[object] = []
        while len(events) < limit:
            try:
                events.append(self._queue.get_nowait())
            except queue.Empty:
                break
        for event in events:
            self._dispatch(event)
            if handler is not None:
                try:
                    handler(event)
                except Exception:  # pragma: no cover - defensive
                    logger.exception("event sink failed for %r", event)
        return len(events)

    def pending(self) -> int:
        """Approximate queue depth (for the status bar and tests)."""
        return self._queue.qsize()

    def published_count(self) -> int:
        """Total number of events ever published (monotonic)."""
        with self._lock:
            return self._published

    # -- internals ---------------------------------------------------------
    def _remove(self, registration: _Registration) -> None:
        with self._lock:
            bucket = self._handlers.get(registration.kind)
            if not bucket:
                return
            try:
                bucket.remove(registration)
            except ValueError:
                return
            if not bucket:
                self._handlers.pop(registration.kind, None)

    def _dispatch(self, event: object) -> None:
        with self._lock:
            targets = list(self._handlers.get(type(event), ()))
            if _WILDCARD is not type(event):
                targets.extend(self._handlers.get(_WILDCARD, ()))
        for registration in targets:
            try:
                registration.handler(event)
            except Exception:
                logger.exception("event handler failed for %r", event)
