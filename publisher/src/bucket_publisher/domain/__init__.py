"""Domain layer: entities, value objects, events and the error hierarchy.

Out-degree zero: this package imports the standard library only.
"""

from __future__ import annotations

from .events import (
    EntryChanged,
    EntryChange,
    JobFinished,
    JobOutcome,
    JobProgress,
    LocaleChanged,
    PartState,
    PluginDiagnostic,
    ProfileChanged,
)
from .models import (
    BucketProfile,
    ChecksumLevel,
    DriftState,
    EntryOrigin,
    EntryStatus,
    MapEntry,
    ObjectRecord,
    ObjectState,
    Severity,
    ValidationIssue,
)

__all__ = [
    "BucketProfile",
    "ChecksumLevel",
    "DriftState",
    "EntryChange",
    "EntryChanged",
    "EntryOrigin",
    "EntryStatus",
    "JobFinished",
    "JobOutcome",
    "JobProgress",
    "LocaleChanged",
    "MapEntry",
    "ObjectRecord",
    "ObjectState",
    "PartState",
    "PluginDiagnostic",
    "ProfileChanged",
    "Severity",
    "ValidationIssue",
]
