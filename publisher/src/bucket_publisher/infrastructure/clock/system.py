"""Wall-clock adapter for the ``Clock`` port.

The composition root injects this; application services never call
``datetime.now``/``time.monotonic`` directly (tests inject a fake instead).
"""

from __future__ import annotations

import time
from datetime import datetime, timezone


class SystemClock:
    """UTC ``now`` plus a monotonic seconds source."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def monotonic(self) -> float:
        return time.monotonic()


__all__ = ["SystemClock"]
