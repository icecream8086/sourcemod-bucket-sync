"""Sync-map entry use cases (DOMAIN-MODEL sections 3, 4 and 5.5).

``EntryService`` owns ``entries``: CRUD with optimistic ``revision``,
validation through the pure domain rules, the ``sync`` toggle state machine,
local-file probing/binding for imported entries, workspace clearing and the
``EntryChanged`` events.

Rules implemented verbatim:

* ``key``/``dest`` are stored as the user typed them (only trimmed); the
  effective ``dest`` is derived on demand, never stored (§2, §4.3);
* ``sha256`` is normalized to lowercase 64 hex before storage (§4.4);
* a real content change (``key``/``dest``/``sha256``) or a change of ``sync``
  runs the explicit :mod:`bucket_publisher.domain.status` transition table, so
  ``uploaded`` falls back to ``draft`` and ``disabled`` keeps ``sync = false``
  (§3);
* ``needs_reexport`` follows §5.5: it is set by any transition that changes the
  exported bytes and is *not* set by a local-path-only rebind with identical
  ``size``/``sha256``;
* every event is published after the catalog write returned (i.e. committed);
* events/log lines carry ``entry_id``/``profile_id`` and never an absolute
  ``local_path`` (DOMAIN-MODEL §9).

Pure Python only: no Qt, no sqlite3, no boto3, no ``os``/``pathlib``, no
``tomllib``/``tomlkit``.  File probing uses builtin ``open`` and ``hashlib`` so
the layer stays importable without an OS-specific adapter; time comes from the
injected :class:`~bucket_publisher.ports.clock.Clock`.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, replace
from typing import Mapping, NamedTuple, Sequence

from ..domain.dest import resolve_dest
from ..domain.errors import StorageError, ValidationFailure
from ..domain.events import EntryChanged
from ..domain.models import (
    DriftState,
    EntryOrigin,
    EntryStatus,
    MapEntry,
    ObjectState,
    Severity,
    ValidationIssue,
)
from ..domain.status import EntryEvent, apply as apply_transition
from ..domain.validation import (
    normalize_sha256,
    validate_entry,
    validate_key,
    validate_sha256,
)
from ..ports.catalog import CatalogSession, CatalogStore
from ..ports.clock import Clock
from ..ports.events import EventBus
from .catalog_service import STORE_NOT_FOUND, require_profile_row

logger = logging.getLogger(__name__)

PROBE_CHUNK_BYTES = 1024 * 1024
ENTRY_SCAN_LIMIT = 100_000
KEY_SUFFIX_ATTEMPTS = 1_000

#: DOMAIN-MODEL section 4.0: extension (lowercase) -> suggested key prefix.
#: The document names ``constants.py`` as the single home; ``constants.py`` is
#: outside this task's write scope, so the table lives here and is re-exported.
DEFAULT_KEY_PREFIXES: Mapping[str, str] = {
    ".vpk": "maps/",
    ".bsp": "maps/",
    ".vmt": "materials/",
    ".vtf": "materials/",
}
DEFAULT_KEY_PREFIX = "addons/"


class _Unset:
    """Sentinel for ``update_entry`` keyword arguments (``None`` is a value)."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return "UNSET"


UNSET = _Unset()


class FileProbe(NamedTuple):
    """Result of :meth:`EntryService.probe_file` (tuple-unpackable)."""

    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class ClearReport:
    """What :meth:`EntryService.clear_workspace` removed."""

    profile_id: int
    entries: int
    sessions: int


def _basename(path: str) -> str:
    """Last path component without importing ``os``/``pathlib``."""
    return str(path).replace("\\", "/").rsplit("/", 1)[-1]


def _stored_dest(raw: object) -> str | None:
    """``dest`` is stored as raw text, only trimmed (DOMAIN-MODEL §2)."""
    if raw is None:
        return None
    text = str(raw).strip()
    return text or None


def _errors(issues: Sequence[ValidationIssue]) -> tuple[ValidationIssue, ...]:
    return tuple(issue for issue in issues if issue.severity is Severity.ERROR)


def _suggest_candidate(path: str) -> str:
    """§4.0 steps 1-3: prefix by extension + stem (last extension only)."""
    basename = _basename(path)
    if basename == "":
        return ""
    dot = basename.rfind(".")
    if dot < 0:
        extension, stem = "", basename
    else:
        extension, stem = basename[dot:].lower(), basename[:dot]
    if stem == "" or "\\" in stem or any(
        ord(char) <= 0x1F or ord(char) == 0x7F for char in stem
    ):
        return ""
    return DEFAULT_KEY_PREFIXES.get(extension, DEFAULT_KEY_PREFIX) + stem


# --------------------------------------------------------------------------- #
# use cases
# --------------------------------------------------------------------------- #
class EntryService:
    """Entry CRUD, ``sync`` toggle, file probe/bind and workspace clear."""

    def __init__(
        self,
        catalog: CatalogStore,
        events: EventBus,
        clock: Clock,
    ) -> None:
        self._catalog = catalog
        self._events = events
        self._clock = clock

    # -- queries -------------------------------------------------------
    def list_entries(
        self,
        profile_id: int,
        *,
        status: EntryStatus | None = None,
        sync: bool | None = None,
        search: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> list[MapEntry]:
        with self._catalog.read() as session:
            return list(
                session.entries.list(
                    int(profile_id),
                    status=status,
                    sync=sync,
                    search=search,
                    limit=limit,
                    offset=offset,
                )
            )

    def get_entry(self, entry_id: int) -> MapEntry | None:
        with self._catalog.read() as session:
            return session.entries.get(int(entry_id))

    def require_entry(self, entry_id: int) -> MapEntry:
        entry = self.get_entry(entry_id)
        if entry is None:
            raise StorageError(
                f"entry {entry_id} does not exist", code=STORE_NOT_FOUND
            )
        return entry

    def counts(self, profile_id: int) -> Mapping[EntryStatus, int]:
        with self._catalog.read() as session:
            return dict(session.entries.counts(int(profile_id)))

    def preview_dest(
        self,
        key: str,
        raw_dest: str | None = None,
        *,
        filename_encoding: str = "url",
    ) -> tuple[str, tuple[ValidationIssue, ...]]:
        """Derived destination for display (never written back, §4.3)."""
        return resolve_dest(raw_dest, key, filename_encoding=filename_encoding)

    # -- file helpers --------------------------------------------------
    def probe_file(self, path: str) -> FileProbe:
        """Stream one file and return ``(size, sha256)``.

        Reading happens in ``PROBE_CHUNK_BYTES`` chunks so a multi-GiB VPK keeps
        a flat memory profile; the digest is the whole-file SHA-256 (ADR-009).
        """
        digest = hashlib.sha256()
        size = 0
        try:
            with open(path, "rb") as handle:
                while True:
                    chunk = handle.read(PROBE_CHUNK_BYTES)
                    if not chunk:
                        break
                    digest.update(chunk)
                    size += len(chunk)
        except OSError as exc:
            # DOMAIN-MODEL §9: events/log lines never carry an absolute path.
            raise StorageError(
                f"cannot read the selected file ({_basename(path)}): {exc}",
                code="STORE_READ",
                path=_basename(path),
                cause=exc,
            ) from exc
        return FileProbe(size=size, sha256=digest.hexdigest())

    def suggest_key(self, profile_id: int, path: str) -> str:
        """§4.0 default key suggestion; ``""`` means "ask the user"."""
        candidate = _suggest_candidate(path)
        if candidate == "" or _errors(validate_key(candidate)):
            return ""
        with self._catalog.read() as session:
            if session.entries.find_by_key(int(profile_id), candidate):
                for suffix in range(2, KEY_SUFFIX_ATTEMPTS + 2):
                    attempt = f"{candidate}-{suffix}"
                    if _errors(validate_key(attempt)):
                        return ""
                    if not session.entries.find_by_key(int(profile_id), attempt):
                        return attempt
                return ""
        return candidate

    # -- commands ------------------------------------------------------
    def create_entry(
        self,
        profile_id: int,
        key: str,
        *,
        dest: str | None = None,
        sync: bool = True,
        sha256: str | None = None,
        local_path: str | None = None,
        size: int | None = None,
        origin: EntryOrigin = EntryOrigin.MANUAL,
    ) -> MapEntry:
        """Validate and insert one draft entry (``dest`` only when explicit)."""
        issues = validate_entry(key, dest, sync, sha256)
        if _errors(issues):
            raise ValidationFailure(issues)
        now = self._clock.now()
        entry = MapEntry(
            profile_id=int(profile_id),
            key=key,
            dest=_stored_dest(dest),
            sync=bool(sync),
            sha256=normalize_sha256(sha256),
            local_path=local_path or None,
            size=size,
            origin=EntryOrigin(origin),
            status=EntryStatus.DRAFT,
            revision=1,
            needs_reexport=True,
        )

        def write(session: CatalogSession) -> MapEntry:
            require_profile_row(session, profile_id)
            return session.entries.insert(entry, now=now)

        created = self._catalog.write(write)
        logger.info(
            "entry.created id=%s profile=%s key=%s",
            created.id,
            created.profile_id,
            created.key,
        )
        self._publish(
            created, "created", fields=("key", "dest", "sync", "sha256", "status")
        )
        return created

    def update_entry(
        self,
        entry_id: int,
        *,
        key: object = UNSET,
        dest: object = UNSET,
        sync: object = UNSET,
        sha256: object = UNSET,
        local_path: object = UNSET,
        size: object = UNSET,
        expected_revision: int | None = None,
    ) -> MapEntry:
        """Update editable fields with optimistic ``revision``.

        ``UNSET`` means "leave unchanged"; ``None``/``""`` for ``dest`` and
        ``sha256`` explicitly clears the value.  Raises
        :class:`~bucket_publisher.domain.errors.RevisionConflict` when the row
        changed since it was read.
        """
        current = self.require_entry(entry_id)
        raw_key = current.key if key is UNSET else str(key)
        raw_dest = current.dest if dest is UNSET else dest
        raw_sync = current.sync if sync is UNSET else sync
        raw_sha = current.sha256 if sha256 is UNSET else sha256
        issues = validate_entry(raw_key, raw_dest, raw_sync, raw_sha)  # type: ignore[arg-type]
        if _errors(issues):
            raise ValidationFailure(issues)

        stored_dest = _stored_dest(raw_dest)
        stored_sha = normalize_sha256(raw_sha) if isinstance(raw_sha, str) else None
        stored_sync = bool(raw_sync)
        stored_path = current.local_path if local_path is UNSET else (local_path or None)
        stored_size = current.size if size is UNSET else size

        candidate = replace(
            current,
            key=raw_key,
            dest=stored_dest,
            sync=stored_sync,
            sha256=stored_sha,
            local_path=stored_path,
            size=stored_size,
        )
        changed: set[str] = set()
        if raw_key != current.key:
            changed.add("key")
        if stored_dest != current.dest:
            changed.add("dest")
        if stored_sync != current.sync:
            changed.add("sync")
        if stored_sha != current.sha256:
            changed.add("sha256")
        if stored_path != current.local_path:
            changed.add("local_path")
        if stored_size != current.size:
            changed.add("size")

        status, needs = self._transition_for(candidate, current, changed)
        updated = replace(
            candidate,
            status=status,
            needs_reexport=needs,
            revision=(
                int(expected_revision)
                if expected_revision is not None
                else current.revision
            ),
        )
        now = self._clock.now()

        def write(session: CatalogSession) -> MapEntry:
            return session.entries.update(updated, now=now)

        saved = self._catalog.write(write)
        fields = set(changed)
        if status is not current.status:
            fields.add("status")
        if needs != current.needs_reexport:
            fields.add("needs_reexport")
        change = "status" if status is not current.status or "sync" in changed else "updated"
        logger.info(
            "entry.updated id=%s profile=%s revision=%s fields=%s",
            saved.id,
            saved.profile_id,
            saved.revision,
            ",".join(sorted(fields)),
        )
        self._publish(saved, change, fields=tuple(sorted(fields)))
        return saved

    def set_sync(
        self,
        entry_id: int,
        enabled: bool,
        *,
        expected_revision: int | None = None,
    ) -> MapEntry:
        """Toggle ``sync`` through the §3 table (``disabled`` <-> ``draft``)."""
        current = self.require_entry(entry_id)
        desired = bool(enabled)
        if current.sync is desired:
            return current
        transition = apply_transition(
            current.status,
            EntryEvent.SYNC_ENABLED if desired else EntryEvent.SYNC_DISABLED,
            has_evidence=desired and self._has_remote_evidence(current),
        )
        if not transition.ok and transition.issue is not None:
            raise ValidationFailure((transition.issue,))
        updated = replace(
            current,
            sync=desired,
            status=transition.status,
            needs_reexport=current.needs_reexport or transition.needs_reexport,
            revision=(
                int(expected_revision)
                if expected_revision is not None
                else current.revision
            ),
        )
        now = self._clock.now()

        def write(session: CatalogSession) -> MapEntry:
            return session.entries.update(updated, now=now)

        saved = self._catalog.write(write)
        logger.info(
            "entry.sync id=%s profile=%s sync=%s status=%s revision=%s",
            saved.id,
            saved.profile_id,
            saved.sync,
            saved.status.value,
            saved.revision,
        )
        self._publish(
            saved, "status", fields=("sync", "status", "needs_reexport")
        )
        return saved

    def delete_entry(self, entry_id: int) -> MapEntry:
        """Delete one entry; the bucket object is never touched."""
        current = self.require_entry(entry_id)

        def write(session: CatalogSession) -> int:
            # The revision checked by the adapter is the one read in this same
            # transaction (no "force" / no stale expectation).
            row = session.entries.get(int(entry_id))
            if row is None:
                raise StorageError(
                    f"entry {entry_id} does not exist", code=STORE_NOT_FOUND
                )
            session.entries.delete(int(entry_id), expected_revision=row.revision)
            return int(row.revision)

        deleted_revision = self._catalog.write(write)
        logger.info("entry.deleted id=%s profile=%s", current.id, current.profile_id)
        self._publish(
            replace(current, revision=deleted_revision), "deleted"
        )
        return current

    def attach_local_file(
        self,
        entry_id: int,
        path: str,
        size: int | None = None,
        sha256: str | None = None,
        *,
        expected_revision: int | None = None,
    ) -> MapEntry:
        """Bind a local file to an imported draft (§3 ``R2-04``).

        Fills ``local_path``/``size``/``sha256``; the status stays ``draft``
        (or whatever it was) and no upload is triggered.  ``size``/``sha256``
        are measured with :meth:`probe_file` when the caller does not pass them.
        """
        if not isinstance(path, str) or path.strip() == "":
            raise ValueError("path must be a non-empty string")
        current = self.require_entry(entry_id)
        probe: FileProbe | None = None
        if size is None or sha256 is None:
            probe = self.probe_file(path)
        measured_size = int(size) if size is not None else int(probe.size)  # type: ignore[union-attr]
        measured_sha = sha256 if sha256 is not None else probe.sha256  # type: ignore[union-attr]
        if measured_size < 0:
            raise ValueError("size must be >= 0")
        sha_issues = validate_sha256(measured_sha)
        if _errors(sha_issues):
            raise ValidationFailure(sha_issues)
        stored_sha = normalize_sha256(measured_sha)
        content_changed = stored_sha != current.sha256
        status = current.status
        needs = current.needs_reexport
        if content_changed:
            transition = apply_transition(status, EntryEvent.CONTENT_CHANGED)
            if transition.ok:
                status = transition.status
                needs = needs or transition.needs_reexport
        updated = replace(
            current,
            local_path=path,
            size=measured_size,
            sha256=stored_sha,
            status=status,
            needs_reexport=needs,
            revision=(
                int(expected_revision)
                if expected_revision is not None
                else current.revision
            ),
        )
        now = self._clock.now()

        def write(session: CatalogSession) -> MapEntry:
            return session.entries.update(updated, now=now)

        saved = self._catalog.write(write)
        fields: list[str] = ["local_path", "size", "sha256"]
        if status is not current.status:
            fields.append("status")
        if needs != current.needs_reexport:
            fields.append("needs_reexport")
        logger.info(
            "entry.attached id=%s profile=%s size=%s sha256=%s",
            saved.id,
            saved.profile_id,
            saved.size,
            saved.sha256,
        )
        self._publish(saved, "updated", fields=tuple(fields))
        return saved

    def clear_workspace(self, profile_id: int) -> ClearReport:
        """Delete entries + upload breakpoints of one profile (§3 clear row).

        Bucket objects are never deleted and an already exported
        ``sync_map.toml`` is left alone; only ``entries`` and
        ``upload_sessions``/``upload_parts`` rows go away.  Each row is read
        and then deleted with its own expected revision (no unchecked bulk
        delete): a concurrent edit rolls the whole clear back.
        """

        def write(session: CatalogSession) -> tuple[list[tuple[int, int]], int]:
            rows = session.entries.list(int(profile_id), limit=ENTRY_SCAN_LIMIT)
            deleted = [
                (int(row.id), int(row.revision))
                for row in rows
                if row.id is not None
            ]
            sessions = session.uploads.list_active(int(profile_id))
            removed = 0
            for item in sessions:
                if item.id is None:
                    continue
                session.uploads.delete(
                    int(item.id), expected_revision=int(item.revision)
                )
                removed += 1
            session.entries.delete_many(rows)
            return deleted, removed

        deleted, session_count = self._catalog.write(write)
        for entry_id, revision in deleted:
            self._events.publish(
                EntryChanged(
                    entry_id=entry_id,
                    profile_id=int(profile_id),
                    change="deleted",
                    revision=revision,
                    at=self._clock.now(),
                )
            )
        logger.info(
            "workspace.cleared profile=%s entries=%s sessions=%s",
            profile_id,
            len(deleted),
            session_count,
        )
        return ClearReport(
            profile_id=int(profile_id),
            entries=len(deleted),
            sessions=session_count,
        )

    # -- internals -----------------------------------------------------
    def _transition_for(
        self,
        candidate: MapEntry,
        current: MapEntry,
        changed: set[str],
    ) -> tuple[EntryStatus, bool]:
        """Run the §3 transitions for the fields that changed, in order."""
        status = current.status
        needs = current.needs_reexport
        if changed & {"key", "dest", "sha256"}:
            transition = apply_transition(status, EntryEvent.CONTENT_CHANGED)
            if transition.ok:
                status = transition.status
                needs = needs or transition.needs_reexport
        if "sync" in changed:
            enable = candidate.sync
            transition = apply_transition(
                status,
                EntryEvent.SYNC_ENABLED if enable else EntryEvent.SYNC_DISABLED,
                has_evidence=enable and self._has_remote_evidence(candidate),
            )
            if transition.ok:
                status = transition.status
                needs = needs or transition.needs_reexport
        return status, needs

    def _has_remote_evidence(self, entry: MapEntry) -> bool:
        """§3: ``objects`` row clean and matching size/checksum of this entry."""
        if entry.size is None or not entry.sha256:
            return False
        with self._catalog.read() as session:
            record = session.objects.get(entry.profile_id, entry.key)
        if record is None:
            return False
        if record.state is not ObjectState.UPLOADED:
            return False
        if record.drift is not DriftState.CLEAN:
            return False
        if record.size is None or int(record.size) != int(entry.size):
            return False
        return record.checksum_sha256 == entry.sha256

    def _publish(
        self,
        entry: MapEntry,
        change: str,
        *,
        fields: tuple[str, ...] = (),
    ) -> None:
        if entry.id is None:  # pragma: no cover - repositories always assign
            return
        self._events.publish(
            EntryChanged(
                entry_id=int(entry.id),
                profile_id=int(entry.profile_id),
                change=change,  # type: ignore[arg-type]
                revision=int(entry.revision),
                fields=fields,
                at=self._clock.now(),
            )
        )


__all__ = [
    "DEFAULT_KEY_PREFIXES",
    "DEFAULT_KEY_PREFIX",
    "ENTRY_SCAN_LIMIT",
    "PROBE_CHUNK_BYTES",
    "UNSET",
    "ClearReport",
    "EntryService",
    "FileProbe",
]
