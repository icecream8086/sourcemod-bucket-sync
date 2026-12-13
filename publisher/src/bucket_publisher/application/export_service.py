"""Export the sync map (DOMAIN-MODEL section 4.6 + 5.3, ARCHITECTURE §5.4).

The export gate is implemented verbatim from §4.6::

    include = (sync == false) or (sync == true and status == uploaded)
    exclude = sync == true and status in {draft, failed}
    warning = include and status != uploaded and never uploaded   # EXPORT_NEVER_UPLOADED

so a disabled entry is always written as ``sync = false`` (even when it was
never uploaded), while an enabled draft/failed entry never enters the manifest.

Blocking rules: any error-level issue of an exported entry
(``KEY_*``/``DEST_*``/``SHA256_*``; ``ENTRY_LOCAL_FILE_MISSING`` when
``sync = true``), any ``DEST_CONFLICT_DUPLICATE`` between the profile's enabled
entries (§4.5), and ``EXPORT_EMPTY`` abort the export with a
:class:`~bucket_publisher.domain.errors.ConflictError`; nothing is written.
Warnings/info are reported and do not block.

Write order (§5.3 e): render -> ``SyncMapGateway.write_atomic`` (old bytes stay
intact on failure) -> one catalog write that clears ``needs_reexport`` for the
entries whose revision did not move during the export -> ``ConfigStore`` export
result -> one summary log line.  An atomic-write failure raises before the
catalog write, so ``needs_reexport`` is never wrongly zeroed.

Pure Python only: no Qt, no sqlite3, no boto3, no ``os``/``pathlib``, no
``tomllib``/``tomlkit``.  Existence checks go through an injected callable so a
test can simulate a missing local file without touching the file system.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Callable, Mapping, Sequence

from ..domain.errors import ConflictError, ValidationFailure
from ..domain.models import (
    EntryStatus,
    MapEntry,
    ObjectRecord,
    ObjectState,
    Severity,
    ValidationIssue,
)
from ..domain.validation import (
    find_dest_conflicts,
    make_issue,
    validate_map_entry,
    validate_publish_prerequisites,
)
from ..ports.catalog import CatalogSession, CatalogStore
from ..ports.clock import Clock
from ..ports.events import EventBus
from ..ports.settings import ConfigStore
from ..ports.sync_map import SyncMapGateway
from .sync_map_codec import render_sync_map

logger = logging.getLogger(__name__)

ENTRY_SCAN_LIMIT = 100_000


def _file_exists(path: str) -> bool:
    """Existence probe using builtin ``open`` (the layer may not import ``os``)."""
    try:
        with open(path, "rb"):
            return True
    except OSError:
        return False


@dataclass(frozen=True, slots=True)
class ExportPlan:
    """The §4.6 snapshot: what would be written and what blocks it."""

    profile_id: int
    entries: tuple[MapEntry, ...] = ()
    issues: tuple[ValidationIssue, ...] = ()
    blocking: bool = False
    blocking_entry_ids: tuple[int, ...] = ()
    excluded: int = 0

    @property
    def errors(self) -> tuple[ValidationIssue, ...]:
        return tuple(
            issue for issue in self.issues if issue.severity is Severity.ERROR
        )


@dataclass(frozen=True, slots=True)
class ExportReport:
    """Result of a successful export (path/size/sha256 are shown in the UI)."""

    entries: int
    sha256: str
    path: str
    issues: tuple[ValidationIssue, ...] = ()
    size: int = 0
    stale_entry_ids: tuple[int, ...] = ()


def _errors(issues: Sequence[ValidationIssue]) -> tuple[ValidationIssue, ...]:
    return tuple(issue for issue in issues if issue.severity is Severity.ERROR)


def _ids_from(entries: Sequence[MapEntry]) -> set[int]:
    return {int(entry.id) for entry in entries if entry.id is not None}


class ExportService:
    """Snapshot -> gate -> render -> atomic write -> ``needs_reexport`` reset."""

    def __init__(
        self,
        catalog: CatalogStore,
        config: ConfigStore,
        events: EventBus,
        clock: Clock,
        sync_map: SyncMapGateway,
        *,
        filename_encoding: str = "url",
        path_exists: Callable[[str], bool] | None = None,
    ) -> None:
        self._catalog = catalog
        self._config = config
        self._events = events
        self._clock = clock
        self._sync_map = sync_map
        self._filename_encoding = filename_encoding
        self._path_exists = path_exists if path_exists is not None else _file_exists

    # -- gating --------------------------------------------------------
    def plan_export(self, profile_id: int) -> ExportPlan:
        """Compute the §4.6 snapshot without writing anything."""
        with self._catalog.read() as session:
            rows = list(
                session.entries.list(int(profile_id), limit=ENTRY_SCAN_LIMIT)
            )
            objects: Mapping[str, ObjectRecord] = {
                record.key: record for record in session.objects.list(int(profile_id))
            }
        issues: list[ValidationIssue] = []
        blocking_ids: set[int] = set()
        included: list[MapEntry] = []
        for entry in rows:
            if entry.sync and entry.status is not EntryStatus.UPLOADED:
                # §4.6: an enabled draft/failed entry is excluded, never
                # written as a half-row.
                continue
            included.append(entry)
        for entry in included:
            field_issues = validate_map_entry(entry)
            issues.extend(field_issues)
            if _errors(field_issues):
                blocking_ids |= _ids_from((entry,))
            if entry.sync:
                exists = bool(
                    entry.local_path
                    and self._path_exists(str(entry.local_path))
                )
                prerequisites = validate_publish_prerequisites(
                    entry, local_path_exists=exists
                )
                issues.extend(prerequisites)
                if _errors(prerequisites):
                    blocking_ids |= _ids_from((entry,))
            if entry.status is not EntryStatus.UPLOADED:
                record = objects.get(entry.key)
                uploaded_before = (
                    record is not None and record.state is ObjectState.UPLOADED
                )
                if not uploaded_before:
                    issues.append(
                        make_issue(
                            "EXPORT_NEVER_UPLOADED",
                            field="key",
                            params={"key": entry.key, "count": 1},
                        )
                    )
        # §4.5: duplicate effective destinations block the export.  The scan
        # covers every enabled entry of the profile (a conflict between an
        # uploaded entry and an uploading-elsewhere draft is still a conflict).
        conflicts = find_dest_conflicts(
            [entry for entry in rows if entry.sync],
            filename_encoding=self._filename_encoding,
        )
        issues.extend(conflicts)
        for issue in conflicts:
            if issue.severity is not Severity.ERROR:
                continue
            other = issue.params.get("other_entry_id")
            if isinstance(other, int):
                blocking_ids.add(int(other))
        if not included:
            issues.append(make_issue("EXPORT_EMPTY", params={"excluded": len(rows)}))
        blocking = bool(_errors(issues))
        return ExportPlan(
            profile_id=int(profile_id),
            entries=tuple(included),
            issues=tuple(issues),
            blocking=blocking,
            blocking_entry_ids=tuple(sorted(blocking_ids)),
            excluded=len(rows) - len(included),
        )

    # -- export --------------------------------------------------------
    def export(self, profile_id: int, path: str) -> ExportReport:
        """Write ``sync_map.toml`` to ``path`` atomically.

        Raises :class:`ConflictError` when the gate blocks (``entry_ids`` names
        the offending rows; ``issues`` carries every error) and lets the
        gateway's ``StorageError`` (``EXPORT_ATOMIC_REPLACE_FAILED``) escape on
        a failed replace, in which case the old file keeps its bytes and
        ``needs_reexport`` is untouched.
        """
        if not isinstance(path, str) or path.strip() == "":
            raise ValueError("path must be a non-empty string")
        plan = self.plan_export(profile_id)
        if plan.blocking:
            raise self._conflict(plan)
        try:
            # The generated header is always written: the canonical form must be
            # byte-identical between a fresh file and a re-export (§5.1 "重复
            # 导出结果可复现").  The codec cannot preserve hand-written comments
            # yet; M1 intentionally trades comment preservation for determinism.
            text = render_sync_map(
                plan.entries,
                include_header=True,
                filename_encoding=self._filename_encoding,
            )
        except ValidationFailure as exc:
            error = self._conflict(plan)
            error.issues = tuple(exc.issues)  # type: ignore[attr-defined]
            raise error from exc
        data = text.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        started = self._clock.monotonic()
        # Atomic replace: on failure the old bytes stay and no catalog write
        # happens below (so needs_reexport is not cleared).
        self._sync_map.write_atomic(path, data)
        zeroed, stale = self._mark_reexported(plan.entries)
        exported_at = self._clock.now()
        self._config.set_export_result(
            path=path, sha256=digest, at=exported_at
        )
        duration_ms = (self._clock.monotonic() - started) * 1000.0
        # §5.3 e: exactly one summary line, no per-entry logging.
        logger.info(
            "export.done path=%s entries=%d bytes=%d sha256=%s stale=%d"
            " duration_ms=%.1f",
            path,
            len(plan.entries),
            len(data),
            digest,
            len(stale),
            duration_ms,
        )
        return ExportReport(
            entries=len(plan.entries),
            sha256=digest,
            path=path,
            issues=plan.issues,
            size=len(data),
            stale_entry_ids=stale,
        )

    # -- internals -----------------------------------------------------
    def _conflict(self, plan: ExportPlan) -> ConflictError:
        errors = plan.errors
        code = errors[0].code if errors else "EXPORT_EMPTY"
        error = ConflictError(
            f"export blocked by {len(errors)} validation error(s)",
            code=code,
            entry_ids=plan.blocking_entry_ids,
        )
        error.issues = errors  # type: ignore[attr-defined]
        return error

    def _mark_reexported(
        self, entries: Sequence[MapEntry]
    ) -> tuple[tuple[int, ...], tuple[int, ...]]:
        """Clear ``needs_reexport`` for unchanged revisions only (§5.4).

        The optimistic write takes the entities it read inside the transaction:
        rows whose revision moved during the export are reported as ``stale``
        and are *not* cleared (the UI then says "changed after export").
        """
        snapshot = {
            int(entry.id): int(entry.revision)
            for entry in entries
            if entry.id is not None
        }
        now = self._clock.now()

        def write(session: CatalogSession) -> tuple[tuple[int, ...], tuple[int, ...]]:
            zeroed: list[MapEntry] = []
            stale: list[int] = []
            for entry_id, revision in snapshot.items():
                current = session.entries.get(entry_id)
                if current is None:
                    # Deleted while exporting: nothing to mark.
                    continue
                if int(current.revision) == revision:
                    zeroed.append(current)
                else:
                    stale.append(entry_id)
            session.entries.mark_reexported(zeroed, now=now)
            return (
                tuple(sorted(int(entry.id) for entry in zeroed if entry.id is not None)),
                tuple(sorted(stale)),
            )

        return self._catalog.write(write)


__all__ = ["ENTRY_SCAN_LIMIT", "ExportPlan", "ExportReport", "ExportService"]
