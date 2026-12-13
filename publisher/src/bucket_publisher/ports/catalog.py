"""``CatalogStore`` port: the workspace database boundary (ORM + optimistic locking).

The catalog is accessed **only through an ORM** (SQLAlchemy 2.0 ORM in the
adapter). Hand-built SQL strings for data access are forbidden; the adapter may
use SQLAlchemy Core for PRAGMAs/DDL only.

Concurrency contract (user requirement, 2026-12-05):

* every mutable entity carries ``revision``; a read returns that revision;
* every update/delete passes the revision the caller read and the adapter
  performs the compare inside the write transaction (``WHERE revision = ?`` /
  ``version_id_col``); a mismatch raises :class:`~bucket_publisher.domain.errors.RevisionConflict`;
* inserts are append-only and need no expectation;
* ``write(fn)`` runs in one serialized writer thread/transaction, so a
  read-modify-write inside ``fn`` is atomic *and* version-checked.

A ``write`` callback must not call ``store.write`` again (same thread: refused).
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import datetime
from typing import Callable, Mapping, Protocol, Sequence, TypeVar

from ..domain.models import (
    BucketProfile,
    EntryStatus,
    MapEntry,
    ObjectRecord,
    ProfileCapability,
    UploadPart,
    UploadSession,
)

T = TypeVar("T")


class ProfileRepository(Protocol):
    def list(self) -> Sequence[BucketProfile]: ...

    def get(self, profile_id: int) -> BucketProfile | None: ...

    def find_identity(
        self, endpoint: str, bucket: str, region: str, path_style: bool
    ) -> BucketProfile | None: ...

    def insert(self, profile: BucketProfile, *, now: datetime) -> BucketProfile: ...

    def update(self, profile: BucketProfile, *, now: datetime) -> BucketProfile:
        """Optimistic: ``profile.revision`` is the expected version."""
        ...

    def delete(self, profile_id: int, *, expected_revision: int) -> None: ...


class CapabilityRepository(Protocol):
    def get(self, profile_id: int) -> ProfileCapability | None: ...

    def replace(
        self, capability: ProfileCapability, *, expected_revision: int | None
    ) -> ProfileCapability:
        """Replace snapshot + degraded rows atomically.

        ``expected_revision`` is the revision of the row being replaced, or
        ``None`` when no row exists yet (insert-only); a wrong expectation
        raises ``RevisionConflict`` and leaves the old snapshot untouched.
        """
        ...


class EntryRepository(Protocol):
    def list(
        self,
        profile_id: int,
        *,
        status: EntryStatus | None = None,
        sync: bool | None = None,
        search: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> Sequence[MapEntry]: ...

    def get(self, entry_id: int) -> MapEntry | None: ...

    def find_by_key(self, profile_id: int, key: str) -> Sequence[MapEntry]: ...

    def insert(self, entry: MapEntry, *, now: datetime) -> MapEntry: ...

    def update(self, entry: MapEntry, *, now: datetime) -> MapEntry:
        """Optimistic: ``entry.revision`` is the expected version; bumps it."""
        ...

    def delete(self, entry_id: int, *, expected_revision: int) -> None: ...

    def delete_many(self, entries: Sequence[MapEntry]) -> None:
        """Delete several rows, each guarded by its own expected revision."""
        ...

    def mark_reexported(
        self, entries: Sequence[MapEntry], *, now: datetime
    ) -> Sequence[MapEntry]:
        """Clear ``needs_reexport``; one optimistic write per row, bumps revision."""
        ...

    def counts(self, profile_id: int) -> Mapping[EntryStatus, int]: ...


class ObjectRepository(Protocol):
    def get(self, profile_id: int, key: str) -> ObjectRecord | None: ...

    def list(self, profile_id: int) -> Sequence[ObjectRecord]: ...

    def insert(self, record: ObjectRecord, *, now: datetime) -> ObjectRecord: ...

    def update(self, record: ObjectRecord, *, now: datetime) -> ObjectRecord:
        """Optimistic cache refresh; ``record.revision`` is the expected version."""
        ...

    def delete(
        self, profile_id: int, key: str, *, expected_revision: int
    ) -> None: ...


class UploadRepository(Protocol):
    def find_resumable(
        self, profile_id: int, key: str, sha256: str
    ) -> UploadSession | None:
        """Session with state pending/uploading/completing for this content."""
        ...

    def get(self, session_id: int) -> UploadSession | None: ...

    def list_active(self, profile_id: int) -> Sequence[UploadSession]: ...

    def insert(self, session: UploadSession, *, now: datetime) -> UploadSession: ...

    def update(self, session: UploadSession, *, now: datetime) -> UploadSession:
        """Optimistic: ``session.revision`` is the expected version."""
        ...

    def delete(self, session_id: int, *, expected_revision: int) -> None: ...


class UploadPartRepository(Protocol):
    def list(self, session_id: int) -> Sequence[UploadPart]: ...

    def insert_many(
        self, parts: Sequence[UploadPart], *, now: datetime
    ) -> Sequence[UploadPart]: ...

    def update(self, part: UploadPart, *, now: datetime) -> UploadPart:
        """Optimistic: ``part.revision`` is the expected version."""
        ...

    def delete(
        self, session_id: int, part_number: int, *, expected_revision: int
    ) -> None: ...


class CatalogSession(Protocol):
    """The six repositories that share one ORM session/transaction."""

    profiles: ProfileRepository
    capabilities: CapabilityRepository
    entries: EntryRepository
    objects: ObjectRepository
    uploads: UploadRepository
    upload_parts: UploadPartRepository


class CatalogStore(Protocol):
    """Open/close + serialised writes + isolated reads."""

    @property
    def schema_version(self) -> int: ...

    def read(self) -> AbstractContextManager[CatalogSession]:
        """Open a read session; closes on exit. Never writes."""
        ...

    def write(self, fn: Callable[[CatalogSession], T]) -> T:
        """Run ``fn`` in one serialized transaction on the writer thread."""
        ...

    def close(self) -> None: ...
