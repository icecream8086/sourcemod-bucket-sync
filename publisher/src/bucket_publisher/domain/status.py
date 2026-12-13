"""``EntryStatus`` state machine (DOMAIN-MODEL section 3) and §5.5 derivation.

``EntryStatus`` answers "may this entry enter ``sync_map.toml``, and as what" --
it never describes transport progress (an entry stays ``draft``/``failed``
while its upload job runs; that lives in ``upload_sessions``/the job registry).

The transition table below is *explicit*: adding a state or an event means
adding a row, not editing branches.  Illegal transitions never raise: they
return a result with ``ok=False`` plus an ``ENTRY_INVALID_TRANSITION`` issue
(an internal guard -- the UI should not be able to trigger one, so it is not a
DOMAIN-MODEL §4.7 user-facing code).

``needs_reexport`` is derived, never set by the UI (§5.5): any transition that
changes what the next export writes sets it, a content change always does, and
idempotent re-delivery of an event does not.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Mapping

from .models import EntryStatus, ValidationIssue
from .validation import make_issue


class EntryEvent(StrEnum):
    """Events that move the entry state machine (DOMAIN-MODEL section 3)."""

    UPLOAD_SUCCEEDED = "upload_succeeded"
    UPLOAD_FAILED = "upload_failed"
    CONTENT_CHANGED = "content_changed"
    SYNC_DISABLED = "sync_disabled"
    SYNC_ENABLED = "sync_enabled"


# Changes that do NOT touch the exported bytes (§5.5): a matching ``objects``
# row, a local-path-only change with identical size/sha256, an app start.
NO_REEXPORT_EVENTS = frozenset(
    {"local_path_changed", "objects_hit", "app_started"}
)
REEXPORT_EVENTS = frozenset(event.value for event in EntryEvent)

# §3 transition table: (current status, event) -> allowed target(s).  The
# ``disabled + sync_enabled`` row is the only conditional one: "evidence" (an
# ``objects`` row that is clean and matches size/checksum) chooses ``uploaded``,
# otherwise the entry goes back to ``draft``.
TRANSITIONS: Mapping[tuple[EntryStatus, EntryEvent], tuple[EntryStatus, ...]] = {
    (EntryStatus.DRAFT, EntryEvent.UPLOAD_SUCCEEDED): (EntryStatus.UPLOADED,),
    (EntryStatus.FAILED, EntryEvent.UPLOAD_SUCCEEDED): (EntryStatus.UPLOADED,),
    # Idempotent re-delivery (a job finishing twice is a bug, but do not force
    # a bogus state change because of it).
    (EntryStatus.UPLOADED, EntryEvent.UPLOAD_SUCCEEDED): (EntryStatus.UPLOADED,),
    (EntryStatus.DRAFT, EntryEvent.UPLOAD_FAILED): (EntryStatus.FAILED,),
    (EntryStatus.FAILED, EntryEvent.UPLOAD_FAILED): (EntryStatus.FAILED,),
    # Content/key/dest/sha256 change or explicit remote drift: uploaded and
    # failed fall back to draft; a disabled entry stays disabled (sync=false)
    # while its exported bytes still change.
    (EntryStatus.DRAFT, EntryEvent.CONTENT_CHANGED): (EntryStatus.DRAFT,),
    (EntryStatus.UPLOADED, EntryEvent.CONTENT_CHANGED): (EntryStatus.DRAFT,),
    (EntryStatus.FAILED, EntryEvent.CONTENT_CHANGED): (EntryStatus.DRAFT,),
    (EntryStatus.DISABLED, EntryEvent.CONTENT_CHANGED): (EntryStatus.DISABLED,),
    (EntryStatus.DRAFT, EntryEvent.SYNC_DISABLED): (EntryStatus.DISABLED,),
    (EntryStatus.UPLOADED, EntryEvent.SYNC_DISABLED): (EntryStatus.DISABLED,),
    (EntryStatus.FAILED, EntryEvent.SYNC_DISABLED): (EntryStatus.DISABLED,),
    (EntryStatus.DISABLED, EntryEvent.SYNC_DISABLED): (EntryStatus.DISABLED,),
    (EntryStatus.DISABLED, EntryEvent.SYNC_ENABLED): (
        EntryStatus.UPLOADED,
        EntryStatus.DRAFT,
    ),
    (EntryStatus.DRAFT, EntryEvent.SYNC_ENABLED): (EntryStatus.DRAFT,),
    (EntryStatus.UPLOADED, EntryEvent.SYNC_ENABLED): (EntryStatus.UPLOADED,),
    (EntryStatus.FAILED, EntryEvent.SYNC_ENABLED): (EntryStatus.FAILED,),
}

# ``publish.feature``: only draft and failed entries are upload candidates.
PUBLISH_CANDIDATE_STATUSES: tuple[EntryStatus, ...] = (
    EntryStatus.DRAFT,
    EntryStatus.FAILED,
)


@dataclass(frozen=True, slots=True)
class Transition:
    """Outcome of :func:`apply`; ``issue`` is set only when ``ok`` is False."""

    ok: bool
    status: EntryStatus
    needs_reexport: bool
    issue: ValidationIssue | None = None


def _coerce_event(event: EntryEvent | str) -> EntryEvent | None:
    if isinstance(event, EntryEvent):
        return event
    try:
        return EntryEvent(event)
    except ValueError:
        return None


def can_transition(current: EntryStatus, event: EntryEvent | str) -> bool:
    """True when ``event`` is legal from ``current`` (never raises)."""
    parsed = _coerce_event(event)
    if parsed is None:
        return False
    return (current, parsed) in TRANSITIONS


def needs_reexport(event: EntryEvent | str) -> bool:
    """§5.5: does this change require a new export?"""
    if isinstance(event, EntryEvent):
        return event.value in REEXPORT_EVENTS
    return str(event) in REEXPORT_EVENTS


def apply(
    current: EntryStatus,
    event: EntryEvent | str,
    *,
    has_evidence: bool = False,
) -> Transition:
    """Apply ``event`` to ``current``; illegal transitions return ``ok=False``.

    ``has_evidence`` is only consulted for ``disabled -> sync_enabled``: the
    entry returns to ``uploaded`` when an ``objects`` row proves the remote
    object matches, otherwise it re-enters ``draft``.
    """
    parsed = _coerce_event(event)
    if parsed is None:
        return Transition(
            ok=False,
            status=current,
            needs_reexport=False,
            issue=make_issue(
                "ENTRY_INVALID_TRANSITION",
                field="status",
                params={"from": current.value, "event": str(event)},
            ),
        )
    targets = TRANSITIONS.get((current, parsed))
    if targets is None:
        return Transition(
            ok=False,
            status=current,
            needs_reexport=False,
            issue=make_issue(
                "ENTRY_INVALID_TRANSITION",
                field="status",
                params={"from": current.value, "event": parsed.value},
            ),
        )
    if current is EntryStatus.DISABLED and parsed is EntryEvent.SYNC_ENABLED:
        target = EntryStatus.UPLOADED if has_evidence else EntryStatus.DRAFT
    else:
        target = targets[0]
    changed = target is not current
    if parsed is EntryEvent.CONTENT_CHANGED:
        # The exported bytes may change even when the status stays the same
        # (a disabled entry keeps sync=false but its key/dest/sha256 changed).
        reexport = True
    else:
        reexport = changed
    return Transition(ok=True, status=target, needs_reexport=reexport)


def is_publish_candidate(status: EntryStatus) -> bool:
    """True for the statuses a publish batch selects (§publish.feature)."""
    return status in PUBLISH_CANDIDATE_STATUSES


__all__ = [
    "NO_REEXPORT_EVENTS",
    "PUBLISH_CANDIDATE_STATUSES",
    "REEXPORT_EVENTS",
    "TRANSITIONS",
    "EntryEvent",
    "Transition",
    "apply",
    "can_transition",
    "is_publish_candidate",
    "needs_reexport",
]
