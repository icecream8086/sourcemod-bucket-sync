"""``EventPump``: the only bridge from worker threads to the UI thread (ADR-017).

A ``QTimer(50ms)`` on T-main drains the ``EventBus`` queue, dispatches to the
registered subscribers (always on T-main) and re-emits each event as a Qt
signal for the views. There is no second channel and no ``qt_bridge``.
"""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QTimer, Signal

from ..constants import EVENT_PUMP_BATCH, EVENT_PUMP_INTERVAL_MS
from ..ports.events import EventBus

logger = logging.getLogger(__name__)


class EventPump(QObject):
    """Pumps ``EventBus`` events into Qt signals on the GUI thread."""

    eventReceived = Signal(object)

    def __init__(
        self,
        bus: EventBus,
        parent: QObject | None = None,
        *,
        interval_ms: int = EVENT_PUMP_INTERVAL_MS,
        batch: int = EVENT_PUMP_BATCH,
    ) -> None:
        super().__init__(parent)
        self._bus = bus
        self._batch = max(1, int(batch))
        self._delivered = 0
        self._timer = QTimer(self)
        self._timer.setObjectName("eventPumpTimer")
        self._timer.setInterval(max(1, int(interval_ms)))
        self._timer.timeout.connect(self.pump_once)

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def is_running(self) -> bool:
        return self._timer.isActive()

    @property
    def interval_ms(self) -> int:
        return self._timer.interval()

    # -- work --------------------------------------------------------------
    def pump_once(self) -> int:
        """Drain one batch; returns the number of delivered events."""
        try:
            return self._bus.drain(self._emit, limit=self._batch)
        except Exception:  # pragma: no cover - a broken bus must not kill the window
            logger.exception("event pump drain failed")
            return 0

    def _emit(self, event: object) -> None:
        self._delivered += 1
        self.eventReceived.emit(event)

    @property
    def delivered(self) -> int:
        """Total events pushed to the UI (diagnostics/tests)."""
        return self._delivered
