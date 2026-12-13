"""Import one ``sync_map.toml`` into the catalog (DOMAIN-MODEL section 5.2).

All-or-nothing on syntax errors, per-entry skips on semantic errors: a
malformed document applies nothing and reports ``IMPORT_SYNTAX_ERROR`` with
the 1-based ``line``/``column``; otherwise every valid ``[[files]]`` block is
inserted as one draft ``origin=import`` row in a *single* write transaction.

Imported rows follow §3 exactly: ``status=draft``, ``local_path``/``size`` are
``NULL``, ``sha256`` is preserved (may be empty), ``needs_reexport=1``.  Nothing
is uploaded and no ``objects`` row is written; an existing row with the same
``(profile, key)`` is never overwritten (duplicate keys are explicitly allowed
by §5.2: they become separate entries that share one object at publish time).
Import is append-only, so it needs no optimistic expectation: the only write is
``EntryRepository.insert`` inside one transaction.

Parsing/rendering live in :mod:`bucket_publisher.application.sync_map_codec`;
byte I/O lives behind :class:`~bucket_publisher.ports.sync_map.SyncMapGateway`.
This module is pure Python: no Qt, no sqlite3, no boto3, no ``os``/``pathlib``,
no ``tomllib``/``tomlkit``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Sequence

from ..domain.dest import default_effective_dest, resolve_dest
from ..domain.events import EntryChanged
from ..domain.models import (
    EntryOrigin,
    EntryStatus,
    MapEntry,
    Severity,
    ValidationIssue,
)
from ..domain.validation import make_issue, validate_entry
from ..ports.catalog import CatalogSession, CatalogStore
from ..ports.clock import Clock
from ..ports.events import EventBus
from ..ports.sync_map import SyncMapGateway
from .catalog_service import require_profile_row
from .sync_map_codec import SyncMapFile, SyncMapSyntaxError, parse_sync_map

logger = logging.getLogger(__name__)

#: DOMAIN-MODEL §5.1 requires the import report to note that an explicit
#: ``dest`` equal to the default formula will be written in canonical (omitted)
#: form on the next export.  §4.7 has no code for this note, so this is an
#: application-level INFO code (``validation.import.dest_normalized``).
IMPORT_DEST_NORMALIZED = "IMPORT_DEST_NORMALIZED"

_ABORT_CODES = frozenset({"IMPORT_SYNTAX_ERROR", "IMPORT_MISSING_FILES"})
_SKIP_CODES = frozenset({"IMPORT_ENTRY_SKIPPED", "IMPORT_MISSING_KEY"})


@dataclass(frozen=True, slots=True)
class ImportReport:
    """Outcome of one import: counts plus per-entry issues (never raises)."""

    imported: int
    skipped: int
    issues: tuple[ValidationIssue, ...] = ()
    profile_id: int = 0
    entry_ids: tuple[int, ...] = ()
    path: str = ""

    @property
    def aborted(self) -> bool:
        """True when nothing was applied (syntax error / no ``[[files]]``)."""
        return any(issue.code in _ABORT_CODES for issue in self.issues)

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(
            issue for issue in self.issues if issue.severity is Severity.ERROR
        )

    @property
    def normalized(self) -> int:
        """How many explicit ``dest`` values were semantically the default."""
        return sum(
            1 for issue in self.issues if issue.code == IMPORT_DEST_NORMALIZED
        )


def _errors(issues: Sequence[ValidationIssue]) -> tuple[ValidationIssue, ...]:
    return tuple(issue for issue in issues if issue.severity is Severity.ERROR)


def _is_default_dest(file: SyncMapFile) -> bool:
    """True when the explicit ``dest`` resolves to the omitted-form formula."""
    if not file.dest:
        return False
    effective, effective_issues = resolve_dest(file.dest, file.key)
    default, default_issues = default_effective_dest(file.key)
    if not effective or not default or default_issues or _errors(effective_issues):
        return False
    return effective == default


class ImportService:
    """Parse a sync map and insert its entries in one transaction."""

    def __init__(
        self,
        catalog: CatalogStore,
        events: EventBus,
        clock: Clock,
        sync_map: SyncMapGateway,
    ) -> None:
        self._catalog = catalog
        self._events = events
        self._clock = clock
        self._sync_map = sync_map

    def import_sync_map(self, profile_id: int, path: str) -> ImportReport:
        """Read ``path`` and import it (see :meth:`import_bytes`)."""
        data = self._sync_map.read_bytes(path)
        return self.import_bytes(int(profile_id), data, path=path)

    def parse_and_import(self, profile_id: int, path: str) -> ImportReport:
        """UI-LAYER alias for :meth:`import_sync_map`."""
        return self.import_sync_map(profile_id, path)

    def import_bytes(
        self, profile_id: int, data: str | bytes, *, path: str = ""
    ) -> ImportReport:
        """Import already-read bytes/text; the document is applied atomically."""
        try:
            files, parse_issues = parse_sync_map(data)
        except SyncMapSyntaxError as exc:
            issue = make_issue(
                "IMPORT_SYNTAX_ERROR",
                params={"line": exc.line, "column": exc.column},
            )
            logger.info(
                "import.aborted profile=%s line=%s column=%s",
                profile_id,
                exc.line,
                exc.column,
            )
            return ImportReport(
                imported=0,
                skipped=0,
                issues=(issue,),
                profile_id=int(profile_id),
                path=path,
            )
        issues: list[ValidationIssue] = list(parse_issues)
        skipped = sum(1 for issue in issues if issue.code in _SKIP_CODES)
        valid: list[SyncMapFile] = []
        for index, file in enumerate(files, start=1):
            field_issues = validate_entry(file.key, file.dest, file.sync, file.sha256)
            errors = _errors(field_issues)
            if errors:
                # Defence in depth: the codec already skips invalid entries, but
                # the use case never trusts a caller-supplied parser blindly.
                issues.append(
                    make_issue(
                        "IMPORT_ENTRY_SKIPPED",
                        field=errors[0].field,
                        params={"index": index, "code": errors[0].code},
                    )
                )
                skipped += 1
                continue
            valid.append(file)
            if _is_default_dest(file):
                issues.append(
                    make_issue(
                        IMPORT_DEST_NORMALIZED,
                        severity=Severity.INFO,
                        field="dest",
                        params={"index": index},
                    )
                )
        if not valid:
            logger.info(
                "import.empty profile=%s skipped=%s aborted=%s",
                profile_id,
                skipped,
                any(issue.code in _ABORT_CODES for issue in issues),
            )
            return ImportReport(
                imported=0,
                skipped=skipped,
                issues=tuple(issues),
                profile_id=int(profile_id),
                path=path,
            )

        now = self._clock.now()
        entries = [
            MapEntry(
                profile_id=int(profile_id),
                key=file.key,
                dest=file.dest,
                sync=bool(file.sync),
                sha256=file.sha256,
                local_path=None,
                size=None,
                origin=EntryOrigin.IMPORT,
                status=EntryStatus.DRAFT,
                revision=1,
                needs_reexport=True,
            )
            for file in valid
        ]

        def write(session: CatalogSession) -> list[MapEntry]:
            # One transaction: a failure mid-way rolls the whole import back.
            require_profile_row(session, profile_id)
            return [session.entries.insert(entry, now=now) for entry in entries]

        created = self._catalog.write(write)
        for entry in created:
            if entry.id is None:  # pragma: no cover - repositories assign ids
                continue
            self._events.publish(
                EntryChanged(
                    entry_id=int(entry.id),
                    profile_id=int(entry.profile_id),
                    change="created",
                    revision=int(entry.revision),
                    fields=("key", "dest", "sync", "sha256", "status", "origin"),
                    at=self._clock.now(),
                )
            )
        logger.info(
            "import.done profile=%s imported=%s skipped=%s path=%s",
            profile_id,
            len(created),
            skipped,
            path,
        )
        return ImportReport(
            imported=len(created),
            skipped=skipped,
            issues=tuple(issues),
            profile_id=int(profile_id),
            entry_ids=tuple(
                int(entry.id) for entry in created if entry.id is not None
            ),
            path=path,
        )


__all__ = ["IMPORT_DEST_NORMALIZED", "ImportReport", "ImportService"]
