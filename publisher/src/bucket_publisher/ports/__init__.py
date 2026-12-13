"""Ports: the abstractions the application and the UI depend on.

Protocols only, plus cross-layer DTOs. Depends on ``domain`` and the standard
library; never on a third-party runtime (ARCHITECTURE section 3).
"""

from __future__ import annotations

from .clock import Clock
from .events import EventBus, ProgressSink, Subscription

__all__ = ["Clock", "EventBus", "ProgressSink", "Subscription"]
