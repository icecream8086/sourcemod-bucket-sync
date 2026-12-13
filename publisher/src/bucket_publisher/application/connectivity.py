"""In-memory connectivity projection (``ConnectivityState``).

The settings/overview UI needs one cheap answer to "is the active bucket
reachable right now?".  It is *not* persisted: probing results live in
``profile_capabilities`` and load/save errors live only in the log.  This class
is the runtime projection that controllers read on ``T-main``.

No Qt, no I/O.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(slots=True)
class ConnectivityState:
    """Thread-safe snapshot of the latest connectivity observations."""

    online: bool = True
    last_probe_at: datetime | None = None
    last_success_at: datetime | None = None
    last_error_code: str | None = None
    degraded: tuple[str, ...] = ()
    _lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False
    )

    # -- updates -------------------------------------------------------
    def apply_capabilities(self, capabilities: Any, *, at: datetime | None = None) -> None:
        """Apply a successful probe (``StorageCapabilities``)."""
        with self._lock:
            self.online = True
            self.last_probe_at = at or getattr(capabilities, "probed_at", None)
            self.last_success_at = self.last_probe_at
            self.last_error_code = None
            self.degraded = tuple(
                sorted(
                    code.value if hasattr(code, "value") else str(code)
                    for code in getattr(capabilities, "degraded", ())
                )
            )

    def note_probe_failure(
        self, error_code: str, *, at: datetime | None = None
    ) -> None:
        """Record a failed probe; the assumed capabilities still allow upload."""
        with self._lock:
            self.online = False
            self.last_probe_at = at
            self.last_error_code = error_code

    def note_transfer_failure(self, error_code: str) -> None:
        with self._lock:
            self.online = False
            self.last_error_code = error_code

    def note_transfer_success(self, *, at: datetime | None = None) -> None:
        with self._lock:
            self.online = True
            self.last_error_code = None
            if at is not None:
                self.last_success_at = at

    # -- reads ---------------------------------------------------------
    @property
    def is_online(self) -> bool:
        with self._lock:
            return self.online

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "online": self.online,
                "last_probe_at": self.last_probe_at,
                "last_success_at": self.last_success_at,
                "last_error_code": self.last_error_code,
                "degraded": self.degraded,
            }


__all__ = ["ConnectivityState"]
