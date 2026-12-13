"""``OverviewController``: one read-only snapshot for the dashboard.

The Overview page needs the active bucket profile, the per-status entry counts,
the five most recent ledger rows, a total for the ratio stamps and the two
persisted system readings (the last probe snapshot and the object-cache
summary).  ``refresh()`` reads exactly that set inside a single
:class:`~bucket_publisher.ui.tasks.TaskRunner` job and emits
``snapshotReady(OverviewSnapshot)`` on the GUI thread.

The capability and object readings are **catalog rows, never a probe**: this
module never imports a storage adapter, so the S3 tile can say "OK/degraded as
of <probe time>" and the cache tile can say "N objects, last seen ..." without
a network call.  A missing capability row stays "not probed" -- nothing is
invented here.

Design boundaries (UI-LAYER sections 4/5):

* QtCore only -- this module never imports a widget and never formats text;
* no database/network import: the profile and the counts come from the
  catalog/entry use cases injected by the composition root;
* failures arrive as ``errorOccurred(tuple[ValidationIssue, ...])`` through
  :class:`~bucket_publisher.ui.controllers.base.ControllerBase`, so the view
  only has to translate issue rows;
* an unanswered older refresh is dropped (serial guard), so fast page
  navigation cannot paint a stale profile over a newer one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from PySide6.QtCore import Signal

from ...domain.models import BucketProfile, EntryStatus, MapEntry, ProfileCapability
from .base import ControllerBase

RECENT_LIMIT = 5

#: DOMAIN-MODEL section 7: a persisted probe older than ``[probe]
#: cache_success`` (7 days by default) is shown as stale.  The controller only
#: marks it; it never re-probes on its own.
PROBE_STALE_SECONDS = 7 * 24 * 3600


@dataclass(frozen=True, slots=True)
class OverviewSnapshot:
    """Everything the dashboard renders after one ``refresh()``."""

    profile: BucketProfile | None
    counts: Mapping[EntryStatus, int]
    recent: tuple[MapEntry, ...]
    total_entries: int
    capability: ProfileCapability | None = None
    object_count: int = 0
    last_seen: datetime | None = None
    read_at: datetime | None = None

    def count(self, status: EntryStatus) -> int:
        """Zero-filled count for one status (never raises on a stale enum)."""
        return int(self.counts.get(EntryStatus(status), 0))

    @property
    def has_profile(self) -> bool:
        return self.profile is not None

    @property
    def recent_count(self) -> int:
        return len(self.recent)

    # -- system readings (persisted rows, never a live probe) --------------
    @property
    def has_capability(self) -> bool:
        """True once a probe snapshot was persisted for this profile."""
        return self.capability is not None

    @property
    def degraded_codes(self) -> tuple[str, ...]:
        """Stable capability-degradation codes from the last probe."""
        if self.capability is None:
            return ()
        return tuple(str(code) for code in self.capability.degraded_codes)

    @property
    def s3_degraded(self) -> bool:
        """A probe that failed S3-standard or recorded any degradation."""
        capability = self.capability
        if capability is None:
            return False
        return (not bool(capability.s3_standard)) or bool(self.degraded_codes)

    def probe_age_seconds(self, reference: datetime | None = None) -> int | None:
        """Seconds since ``capability.probed_at`` (``None`` when unknown)."""
        capability = self.capability
        moment = self.read_at if reference is None else reference
        if capability is None or capability.probed_at is None or moment is None:
            return None
        return max(0, int((moment - capability.probed_at).total_seconds()))

    def object_age_seconds(self, reference: datetime | None = None) -> int | None:
        """Seconds since the newest cache hit (``None`` when never seen)."""
        moment = self.read_at if reference is None else reference
        if self.last_seen is None or moment is None:
            return None
        return max(0, int((moment - self.last_seen).total_seconds()))

    # -- derived readings (no extra service calls) -------------------------
    @property
    def draft(self) -> int:
        """Draft rows, as reported by ``ProfileStats``."""
        return self.count(EntryStatus.DRAFT)

    @property
    def uploaded(self) -> int:
        """Uploaded rows, as reported by ``ProfileStats``."""
        return self.count(EntryStatus.UPLOADED)

    @property
    def failed(self) -> int:
        """Failed rows, as reported by ``ProfileStats``."""
        return self.count(EntryStatus.FAILED)

    @property
    def pending(self) -> int:
        """Rows the upload gate would pick up: drafts plus failed retries."""
        return self.draft + self.failed


class OverviewController(ControllerBase):
    """Active profile + status counts + system readings, fetched off the GUI thread."""

    #: ``OverviewSnapshot`` -- one coherent dashboard reading.
    snapshotReady = Signal(object)

    def __init__(
        self,
        catalog_service: Any,
        entry_service: Any,
        translator: object | None = None,
        runner: Any | None = None,
        parent: Any | None = None,
        clock: Any | None = None,
    ) -> None:
        super().__init__(translator, runner, parent)
        self._catalog = catalog_service
        self._entries = entry_service
        self._clock = clock
        self._serial = 0

    # -- queries -----------------------------------------------------------
    def refresh(self) -> None:
        """Read the dashboard snapshot in the task pool (safe to call often)."""
        self._serial += 1
        serial = self._serial

        def work() -> tuple[int, OverviewSnapshot]:
            profile = self._catalog.active_profile()
            if profile is None or profile.id is None:
                return serial, OverviewSnapshot(
                    profile=None,
                    counts={},
                    recent=(),
                    total_entries=0,
                    read_at=self._now(),
                )
            profile_id = int(profile.id)
            stats = self._catalog.stats(profile_id)
            counts = dict(stats.counts)
            recent = tuple(
                self._entries.list_entries(profile_id, limit=RECENT_LIMIT)
            )
            capability = self._catalog.capability(profile_id)
            summary = self._catalog.object_summary(profile_id)
            return serial, OverviewSnapshot(
                profile=profile,
                counts=counts,
                recent=recent,
                total_entries=_total(stats, counts),
                capability=capability,
                object_count=int(summary.count),
                last_seen=summary.last_seen_at,
                read_at=self._now(),
            )

        self._submit(work, on_done=self._on_snapshot)

    def _now(self) -> datetime:
        """One reading for the whole snapshot (injected clock when provided)."""
        if self._clock is not None:
            return self._clock.now()
        return datetime.now(timezone.utc)

    def _on_snapshot(self, payload: tuple[int, OverviewSnapshot]) -> None:
        serial, snapshot = payload
        if serial != self._serial:
            return  # a newer refresh already answered
        self.snapshotReady.emit(snapshot)


def _total(stats: Any, counts: Mapping[EntryStatus, int]) -> int:
    """Prefer the use case's ``ProfileStats.total``; fall back to summing counts."""
    try:
        return int(stats.total)
    except (AttributeError, TypeError, ValueError):  # pragma: no cover - defensive
        return sum(int(value) for value in counts.values())


__all__ = [
    "OverviewController",
    "OverviewSnapshot",
    "PROBE_STALE_SECONDS",
    "RECENT_LIMIT",
]
