"""Domain events.

Frozen dataclass snapshots, no Qt, no secrets, no absolute local paths
(DOMAIN-MODEL section 9). M0 keeps the core fields; the TODOs name the fields
that M2/M3 will add without changing the event names.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

EntryChange = Literal["created", "updated", "deleted", "status"]
JobOutcome = Literal["succeeded", "failed", "canceled"]
PartState = Literal["planned", "uploading", "uploaded", "failed", "paused"]


@dataclass(frozen=True, slots=True)
class EntryChanged:
    """An entry was written to the catalog (published after the commit)."""

    entry_id: int
    profile_id: int
    change: EntryChange
    revision: int
    fields: tuple[str, ...] = ()
    at: datetime | None = None
    # TODO(M1): needs_reexport / derived dest rule for the table model.


@dataclass(frozen=True, slots=True)
class JobProgress:
    """Throttled upload progress (5-10 Hz). Frames may be dropped."""

    job_id: str
    entry_id: int
    key: str
    uploaded_bytes: int = 0
    total_bytes: int = 0
    # TODO(M2): parts_done, attempt, started_at.
    part_states: tuple[PartState, ...] = ()
    bytes_per_sec: float = 0.0
    class_a_estimate: int = 0


@dataclass(frozen=True, slots=True)
class JobFinished:
    """Terminal job state. Published exactly once, including cancel/error."""

    job_id: str
    entry_ids: tuple[int, ...]
    outcome: JobOutcome
    error_code: str | None = None
    error_detail: str | None = None
    class_a_estimate: int = 0


@dataclass(frozen=True, slots=True)
class LocaleChanged:
    """The UI language changed (the only channel; there is no hook for this)."""

    locale: str


@dataclass(frozen=True, slots=True)
class ProfileChanged:
    """The active bucket profile changed; always precedes its uploads."""

    profile_id: int | None = None


@dataclass(frozen=True, slots=True)
class PluginDiagnostic:
    """Placeholder for the M3 plugin diagnostics channel (field set in PLUGIN-CONTRACT)."""

    plugin_id: str
    code: str
    message_key: str = ""
    params: dict[str, str | int] = field(default_factory=dict)
