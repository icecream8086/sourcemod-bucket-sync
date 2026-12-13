"""The one and only cross-thread event channel.

Worker threads call ``publish``; ``EventPump`` on T-main drains the queue on a
``QTimer(50ms)`` and hands events to the UI. There is no second bus and no
``qt_bridge`` (ADR-017).
"""

from __future__ import annotations

from typing import Any, Callable, Protocol, runtime_checkable

EventHandler = Callable[[Any], None]


@runtime_checkable
class Subscription(Protocol):
    """Handle returned by ``subscribe``; cancelling is idempotent."""

    def cancel(self) -> None: ...


@runtime_checkable
class EventBus(Protocol):
    """Publish/subscribe over frozen event snapshots.

    ``subscribe`` takes an event *type*; ``object`` acts as a wildcard that
    receives every event. Handlers always run on the thread that drains the
    queue (T-main), never on the publishing worker thread.
    """

    def publish(self, event: object) -> None: ...

    def subscribe(self, kind: type[Any] | object, handler: EventHandler) -> Subscription: ...


class ProgressSink(Protocol):
    """Callback signature used by the upload engine; adapted to ``EventBus.publish``.

    M0 declares it only so that M2 can implement it without changing ports.
    """

    def on_progress(self, event: object) -> None: ...

    def on_finished(self, event: object) -> None: ...
