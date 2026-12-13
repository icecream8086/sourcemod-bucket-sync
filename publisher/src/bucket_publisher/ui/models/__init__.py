"""Read-only projections of the domain entities for the views.

Nothing here touches a service, the database or the file system: the models
render already-loaded entities and forward user intent through a controller.
"""

from __future__ import annotations

from .entries_model import (
    COLUMN_COUNT,
    Column,
    EntriesTableModel,
    EntryIdRole,
    RawValueRole,
    SortRole,
    StatusRole,
    format_size,
)
from .issues import (
    issue_key,
    issue_text,
    issues_from_exception,
    issues_text,
)

__all__ = [
    "COLUMN_COUNT",
    "Column",
    "EntriesTableModel",
    "EntryIdRole",
    "RawValueRole",
    "SortRole",
    "StatusRole",
    "format_size",
    "issue_key",
    "issue_text",
    "issues_from_exception",
    "issues_text",
]
