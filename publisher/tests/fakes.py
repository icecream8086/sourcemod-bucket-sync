"""Reusable in-memory fakes for application/UI tests.

The centrepiece is :class:`InMemoryCatalog`: a full ``CatalogStore``
implementation (all six repositories) that is honest about the behaviour the
services depend on --

* ``write(fn)`` is one transaction: the callable sees one session, a raised
  exception rolls **all** mutations back (all-or-nothing import);
* optimistic locking everywhere (ports/catalog.py v2): every entity carries
  ``revision``; ``update``/``delete``/``mark_reexported`` compare the revision
  the caller read and raise ``RevisionConflict`` on mismatch, bumping the
  revision on success.  ``capabilities.replace(..., expected_revision=None)``
  is insert-only;
* the ``profiles`` natural key and the resumable-session index raise
  ``StorageError(code="STORE_CONFLICT")`` like the SQLite adapter;
* deleting a profile cascades to capabilities/entries/objects/sessions/parts
  (``ON DELETE CASCADE``); deleting a session cascades to its parts;
* datetimes are stamped from the caller's ``now`` exactly where the adapter
  would stamp them (insert/update/mark_reexported), and ``counts`` is
  zero-filled for all four statuses;
* a ``read()`` session is read-only (writes raise ``StorageError``), mirroring
  the adapter's read connection.

The other fakes (:class:`FakeClock`, :class:`FakeEventBus`,
:class:`FakeConfigStore`, :class:`FakeSyncMapGateway`) follow their ports
exactly so tests never need sleepy clocks, real TOML files or a network.

Pure test code: no Qt, no sqlite3, no boto3.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator, Sequence

from bucket_publisher.domain.errors import RevisionConflict, StorageError
from bucket_publisher.domain.models import (
    BucketProfile,
    EntryOrigin,
    EntryStatus,
    MapEntry,
    ObjectRecord,
    ProfileCapability,
    UploadPart,
    UploadSession,
    UploadSessionState,
)
from bucket_publisher.ports.settings import AppConfig

ACTIVE_SESSION_STATES = frozenset(
    {
        UploadSessionState.PENDING,
        UploadSessionState.UPLOADING,
        UploadSessionState.COMPLETING,
    }
)
ALL_ENTRY_STATUSES: tuple[EntryStatus, ...] = (
    EntryStatus.DRAFT,
    EntryStatus.UPLOADED,
    EntryStatus.FAILED,
    EntryStatus.DISABLED,
)
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


# --------------------------------------------------------------------------- #
# clock / events / config / file gateway
# --------------------------------------------------------------------------- #
class FakeClock:
    """Deterministic ``Clock``; ``advance`` moves both readings."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 1, 2, 3, 4, 5, 6000, tzinfo=timezone.utc)
        self._monotonic = 0.0

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        return self._monotonic

    def advance(self, seconds: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        self._monotonic += float(seconds)
        return self._now

    def set(self, moment: datetime) -> datetime:
        self._now = moment
        return self._now


class _FakeSubscription:
    __slots__ = ("_cancel",)

    def __init__(self, cancel: Callable[[], None]) -> None:
        self._cancel = cancel

    def cancel(self) -> None:
        self._cancel()


class FakeEventBus:
    """Recording ``EventBus``: publishes are captured, never dispatched."""

    def __init__(self) -> None:
        self.events: list[object] = []
        self.published = 0
        self._lock = threading.RLock()
        self._handlers: dict[object, list[Callable[[Any], None]]] = {}

    def publish(self, event: object) -> None:
        with self._lock:
            self.events.append(event)
            self.published += 1

    def subscribe(self, kind: object, handler: Callable[[Any], None]) -> _FakeSubscription:
        with self._lock:
            self._handlers.setdefault(kind, []).append(handler)

        def cancel() -> None:
            with self._lock:
                bucket = self._handlers.get(kind, [])
                if handler in bucket:
                    bucket.remove(handler)

        return _FakeSubscription(cancel)

    # -- test helpers --------------------------------------------------
    def of_type(self, kind: type) -> list[Any]:
        return [event for event in self.events if isinstance(event, kind)]

    def codes(self) -> list[type]:
        return [type(event) for event in self.events]

    def clear(self) -> None:
        with self._lock:
            self.events.clear()


class FakeConfigStore:
    """In-memory ``ConfigStore`` (``config.toml`` semantics, no file)."""

    def __init__(self, config: AppConfig | None = None, *, path: str = "<memory>/config.toml") -> None:
        self.config = config or AppConfig()
        self._path = path
        self.saves = 0
        self.active_profile_calls: list[int | None] = []
        self.export_results: list[tuple[str, str, datetime]] = []
        self.fail_saves = False

    def load(self) -> AppConfig:
        return self.config

    def save(self, config: AppConfig) -> None:
        if self.fail_saves:
            raise StorageError("cannot write config.toml", code="STORE_IO", path=self._path)
        self.config = config
        self.saves += 1

    def set_active_profile(self, profile_id: int | None) -> None:
        self.active_profile_calls.append(profile_id)
        self.save(self.config.with_active_profile(profile_id))

    def set_export_result(self, *, path: str, sha256: str, at: datetime) -> None:
        self.export_results.append((path, sha256, at))
        export = replace(
            self.config.export, last_path=path, last_sha256=sha256, last_at=at
        )
        self.save(replace(self.config, export=export))

    def path(self) -> str:
        return self._path


class FakeSyncMapGateway:
    """In-memory ``SyncMapGateway`` with failure injection."""

    def __init__(self, files: dict[str, bytes] | None = None) -> None:
        self.files: dict[str, bytes] = dict(files or {})
        self.writes: list[tuple[str, bytes]] = []
        self.fail_writes = False
        self.write_error_code = "EXPORT_ATOMIC_REPLACE_FAILED"

    def read_bytes(self, path: str) -> bytes:
        try:
            return self.files[path]
        except KeyError:
            raise StorageError(
                f"cannot read {path}", code="STORE_READ", path=path
            ) from None

    def write_atomic(self, path: str, data: bytes) -> None:
        if self.fail_writes:
            raise StorageError(
                "atomic replace failed",
                code=self.write_error_code,
                path=path,
            )
        self.writes.append((path, data))
        self.files[path] = data

    def exists(self, path: str) -> bool:
        return path in self.files

    # -- test helpers --------------------------------------------------
    def last_text(self) -> str:
        if not self.writes:
            raise AssertionError("no write recorded")
        return self.writes[-1][1].decode("utf-8")

    def text(self, path: str) -> str:
        return self.files[path].decode("utf-8")


# --------------------------------------------------------------------------- #
# in-memory catalog
# --------------------------------------------------------------------------- #
def _like(haystack: str | None, needle: str) -> bool:
    """Simplified SQLite ``LIKE`` for tests: case-insensitive substring."""
    if haystack is None:
        return False
    return needle.casefold() in haystack.casefold()


class InMemoryCatalog:
    """In-memory ``CatalogStore`` (six repositories, one writer, rollback)."""

    def __init__(self, *, now: Callable[[], datetime] | None = None) -> None:
        self.profiles: dict[int, BucketProfile] = {}
        self.entries: dict[int, MapEntry] = {}
        self.capabilities: dict[int, ProfileCapability] = {}
        self.objects: dict[tuple[int, str], ObjectRecord] = {}
        self.sessions: dict[int, UploadSession] = {}
        self.parts: dict[int, list[UploadPart]] = {}
        self._sequence = {"profile": 0, "entry": 0, "session": 0}
        self.writes = 0
        self.reads = 0
        self.write_attempts = 0
        self._entry_inserts = 0
        #: Test hook: raise on the N+1-th entry insert (rollback proof).
        self.fail_entry_insert_after: int | None = None
        self._now = now or (lambda: datetime.now(timezone.utc))

    # -- CatalogStore protocol -----------------------------------------
    @property
    def schema_version(self) -> int:
        return 1

    @contextmanager
    def read(self) -> Iterator["_Session"]:
        self.reads += 1
        yield _Session(self, writable=False)

    def write(self, fn: Callable[["_Session"], Any]) -> Any:
        self.write_attempts += 1
        snapshot = self._snapshot()
        session = _Session(self, writable=True)
        try:
            result = fn(session)
        except BaseException:
            self._restore(snapshot)
            raise
        self.writes += 1
        return result

    def close(self) -> None:
        return None

    # -- snapshot / rollback -------------------------------------------
    def _snapshot(self) -> tuple:
        return (
            dict(self.profiles),
            dict(self.entries),
            dict(self.capabilities),
            dict(self.objects),
            dict(self.sessions),
            {key: list(value) for key, value in self.parts.items()},
            dict(self._sequence),
        )

    def _restore(self, snapshot: tuple) -> None:
        (
            self.profiles,
            self.entries,
            self.capabilities,
            self.objects,
            self.sessions,
            self.parts,
            self._sequence,
        ) = snapshot

    # -- test helpers --------------------------------------------------
    def next_id(self, kind: str) -> int:
        self._sequence[kind] = self._sequence.get(kind, 0) + 1
        return self._sequence[kind]

    def add_profile(self, name: str = "main", bucket: str = "bucket-a", **overrides: Any) -> BucketProfile:
        """Convenience: insert one profile in a committed write."""
        profile = BucketProfile(
            name=name,
            endpoint=overrides.pop("endpoint", "http://127.0.0.1:9000"),
            region=overrides.pop("region", "us-east-1"),
            bucket=bucket,
            **overrides,
        )
        now = self._now()
        return self.write(lambda session: session.profiles.insert(profile, now=now))

    def add_entry(self, profile_id: int, key: str, **overrides: Any) -> MapEntry:
        """Convenience: insert one entry in a committed write (bypasses use case)."""
        entry = MapEntry(profile_id=profile_id, key=key, **overrides)
        now = self._now()
        return self.write(lambda session: session.entries.insert(entry, now=now))

    def entry_rows(self, profile_id: int) -> list[MapEntry]:
        return sorted(
            (row for row in self.entries.values() if row.profile_id == profile_id),
            key=lambda row: int(row.id or 0),
        )


class _Writable:
    """Shared write-guard for the repository fakes."""

    def __init__(self, store: InMemoryCatalog, writable: bool) -> None:
        self._store = store
        self._writable = writable

    def _require_write(self) -> None:
        if not self._writable:
            raise StorageError(
                "catalog session is read-only", code="STORE_IO"
            )

    def _now(self) -> datetime:
        return self._store._now()


class _Session:
    """The six repositories of one transaction."""

    def __init__(self, store: InMemoryCatalog, *, writable: bool) -> None:
        self.profiles = _ProfileRepo(store, writable)
        self.capabilities = _CapabilityRepo(store, writable)
        self.entries = _EntryRepo(store, writable)
        self.objects = _ObjectRepo(store, writable)
        self.uploads = _UploadRepo(store, writable)
        self.upload_parts = _UploadPartRepo(store, writable)


class _ProfileRepo(_Writable):
    def list(self) -> Sequence[BucketProfile]:
        return [self._store.profiles[key] for key in sorted(self._store.profiles)]

    def get(self, profile_id: int) -> BucketProfile | None:
        return self._store.profiles.get(int(profile_id))

    def find_identity(
        self, endpoint: str, bucket: str, region: str, path_style: bool
    ) -> BucketProfile | None:
        for profile in self._store.profiles.values():
            if (
                profile.endpoint == endpoint
                and profile.bucket == bucket
                and profile.region == region
                and profile.path_style == path_style
            ):
                return profile
        return None

    def insert(self, profile: BucketProfile, *, now: datetime) -> BucketProfile:
        self._require_write()
        if self.find_identity(
            profile.endpoint, profile.bucket, profile.region, profile.path_style
        ) is not None:
            raise StorageError(
                "UNIQUE constraint failed: profiles natural key",
                code="STORE_CONFLICT",
            )
        profile_id = self._store.next_id("profile")
        stored = replace(
            profile, id=profile_id, created_at=now, updated_at=now
        )
        self._store.profiles[profile_id] = stored
        return stored

    def update(self, profile: BucketProfile, *, now: datetime) -> BucketProfile:
        self._require_write()
        if profile.id is None:
            raise StorageError("profile has no id", code="STORE_NOT_FOUND")
        current = self._store.profiles.get(int(profile.id))
        if current is None:
            raise StorageError(
                f"profile {profile.id} does not exist", code="STORE_NOT_FOUND"
            )
        if int(profile.revision) != int(current.revision):
            raise RevisionConflict(
                int(profile.id), int(profile.revision), int(current.revision)
            )
        clash = self.find_identity(
            profile.endpoint, profile.bucket, profile.region, profile.path_style
        )
        if clash is not None and clash.id != profile.id:
            raise StorageError(
                "UNIQUE constraint failed: profiles natural key",
                code="STORE_CONFLICT",
            )
        stored = replace(
            profile,
            revision=int(current.revision) + 1,
            created_at=current.created_at,
            updated_at=now,
        )
        self._store.profiles[int(profile.id)] = stored
        return stored

    def delete(self, profile_id: int, *, expected_revision: int) -> None:
        self._require_write()
        profile_id = int(profile_id)
        current = self._store.profiles.get(profile_id)
        if current is None:
            raise StorageError(
                f"profile {profile_id} does not exist", code="STORE_NOT_FOUND"
            )
        if int(current.revision) != int(expected_revision):
            raise RevisionConflict(profile_id, int(expected_revision), int(current.revision))
        self._store.profiles.pop(profile_id, None)
        # ON DELETE CASCADE
        for key in [k for k, v in self._store.entries.items() if v.profile_id == profile_id]:
            self._store.entries.pop(key, None)
        self._store.capabilities.pop(profile_id, None)
        for key in [k for k in self._store.objects if k[0] == profile_id]:
            self._store.objects.pop(key, None)
        for session_id in [
            k for k, v in self._store.sessions.items() if v.profile_id == profile_id
        ]:
            self._store.sessions.pop(session_id, None)
            self._store.parts.pop(session_id, None)


class _CapabilityRepo(_Writable):
    def get(self, profile_id: int) -> ProfileCapability | None:
        return self._store.capabilities.get(int(profile_id))

    def replace(
        self, capability: ProfileCapability, *, expected_revision: int | None
    ) -> ProfileCapability:
        self._require_write()
        profile_id = int(capability.profile_id)
        if profile_id not in self._store.profiles:
            raise StorageError(
                "FOREIGN KEY constraint failed", code="STORE_CONFLICT"
            )
        current = self._store.capabilities.get(profile_id)
        if expected_revision is None:
            if current is not None:
                raise RevisionConflict(profile_id, 0, int(current.revision))
            revision = int(capability.revision)
        else:
            if current is None:
                raise RevisionConflict(profile_id, int(expected_revision), 0)
            if int(current.revision) != int(expected_revision):
                raise RevisionConflict(
                    profile_id, int(expected_revision), int(current.revision)
                )
            revision = int(current.revision) + 1
        stored = replace(
            capability,
            revision=revision,
            degraded_codes=tuple(
                sorted(str(code) for code in capability.degraded_codes)
            ),
        )
        self._store.capabilities[profile_id] = stored
        return stored


class _EntryRepo(_Writable):
    def list(
        self,
        profile_id: int,
        *,
        status: EntryStatus | None = None,
        sync: bool | None = None,
        search: str | None = None,
        limit: int = 500,
        offset: int = 0,
    ) -> Sequence[MapEntry]:
        rows = sorted(
            (
                row
                for row in self._store.entries.values()
                if row.profile_id == int(profile_id)
            ),
            key=lambda row: int(row.id or 0),
        )
        if status is not None:
            wanted = EntryStatus(status)
            rows = [row for row in rows if row.status is wanted]
        if sync is not None:
            rows = [row for row in rows if bool(row.sync) == bool(sync)]
        if search:
            rows = [
                row
                for row in rows
                if _like(row.key, search) or _like(row.dest, search)
            ]
        start = max(0, int(offset))
        stop = start + max(0, int(limit))
        return rows[start:stop]

    def get(self, entry_id: int) -> MapEntry | None:
        return self._store.entries.get(int(entry_id))

    def find_by_key(self, profile_id: int, key: str) -> Sequence[MapEntry]:
        return sorted(
            (
                row
                for row in self._store.entries.values()
                if row.profile_id == int(profile_id) and row.key == key
            ),
            key=lambda row: int(row.id or 0),
        )

    def insert(self, entry: MapEntry, *, now: datetime) -> MapEntry:
        self._require_write()
        if self._store.fail_entry_insert_after is not None:
            self._store._entry_inserts += 1
            if self._store._entry_inserts > self._store.fail_entry_insert_after:
                raise StorageError("injected insert failure", code="STORE_IO")
        if int(entry.profile_id) not in self._store.profiles:
            raise StorageError("FOREIGN KEY constraint failed", code="STORE_CONFLICT")
        if "://" in entry.key:
            raise StorageError(
                "CHECK constraint failed: key NOT LIKE '%://%'",
                code="STORE_CONFLICT",
            )
        if entry.sha256 is not None and not _valid_sha(entry.sha256):
            raise StorageError(
                "CHECK constraint failed: sha256 format", code="STORE_CONFLICT"
            )
        entry_id = self._store.next_id("entry")
        stored = replace(
            entry,
            id=entry_id,
            revision=int(entry.revision),
            needs_reexport=bool(entry.needs_reexport),
            origin=EntryOrigin(entry.origin),
            status=EntryStatus(entry.status),
            sync=bool(entry.sync),
            created_at=now,
            updated_at=now,
        )
        self._store.entries[entry_id] = stored
        return stored

    def update(self, entry: MapEntry, *, now: datetime) -> MapEntry:
        self._require_write()
        if entry.id is None:
            raise StorageError("entry has no id", code="STORE_NOT_FOUND")
        current = self._store.entries.get(int(entry.id))
        if current is None:
            raise StorageError(
                f"entry {entry.id} does not exist", code="STORE_NOT_FOUND"
            )
        actual = int(current.revision)
        if actual != int(entry.revision):
            raise RevisionConflict(int(entry.id), int(entry.revision), actual)
        stored = replace(
            entry,
            revision=actual + 1,
            sync=bool(entry.sync),
            needs_reexport=bool(entry.needs_reexport),
            origin=EntryOrigin(entry.origin),
            status=EntryStatus(entry.status),
            created_at=current.created_at,
            updated_at=now,
        )
        self._store.entries[int(entry.id)] = stored
        return stored

    def delete(self, entry_id: int, *, expected_revision: int) -> None:
        self._require_write()
        entry_id = int(entry_id)
        current = self._store.entries.get(entry_id)
        if current is None:
            raise StorageError(
                f"entry {entry_id} does not exist", code="STORE_NOT_FOUND"
            )
        if int(current.revision) != int(expected_revision):
            raise RevisionConflict(
                entry_id, int(expected_revision), int(current.revision)
            )
        self._store.entries.pop(entry_id, None)

    def delete_many(self, entries: Sequence[MapEntry]) -> None:
        self._require_write()
        for entry in entries:
            if entry.id is None:
                raise StorageError("entry has no id", code="STORE_NOT_FOUND")
            self.delete(int(entry.id), expected_revision=int(entry.revision))

    def mark_reexported(
        self, entries: Sequence[MapEntry], *, now: datetime
    ) -> Sequence[MapEntry]:
        self._require_write()
        updated: list[MapEntry] = []
        for entry in entries:
            if entry.id is None:
                raise StorageError("entry has no id", code="STORE_NOT_FOUND")
            entry_id = int(entry.id)
            current = self._store.entries.get(entry_id)
            if current is None:
                raise StorageError(
                    f"entry {entry_id} does not exist", code="STORE_NOT_FOUND"
                )
            if int(current.revision) != int(entry.revision):
                raise RevisionConflict(
                    entry_id, int(entry.revision), int(current.revision)
                )
            stored = replace(
                current,
                needs_reexport=False,
                revision=int(current.revision) + 1,
                updated_at=now,
            )
            self._store.entries[entry_id] = stored
            updated.append(stored)
        return updated

    def counts(self, profile_id: int) -> dict[EntryStatus, int]:
        counts = {status: 0 for status in ALL_ENTRY_STATUSES}
        for row in self._store.entries.values():
            if row.profile_id == int(profile_id):
                counts[EntryStatus(row.status)] += 1
        return counts


class _ObjectRepo(_Writable):
    def get(self, profile_id: int, key: str) -> ObjectRecord | None:
        return self._store.objects.get((int(profile_id), key))

    def insert(self, record: ObjectRecord, *, now: datetime) -> ObjectRecord:
        self._require_write()
        profile_id = int(record.profile_id)
        if profile_id not in self._store.profiles:
            raise StorageError("FOREIGN KEY constraint failed", code="STORE_CONFLICT")
        if (profile_id, record.key) in self._store.objects:
            raise StorageError(
                "UNIQUE constraint failed: objects primary key",
                code="STORE_CONFLICT",
            )
        stamp = record.last_seen_at if record.last_seen_at is not None else now
        stored = replace(
            record, last_seen_at=stamp, revision=int(record.revision)
        )
        self._store.objects[(profile_id, record.key)] = stored
        return stored

    def update(self, record: ObjectRecord, *, now: datetime) -> ObjectRecord:
        self._require_write()
        key = (int(record.profile_id), record.key)
        current = self._store.objects.get(key)
        if current is None:
            raise StorageError(
                f"object {record.key!r} does not exist", code="STORE_NOT_FOUND"
            )
        if int(current.revision) != int(record.revision):
            raise RevisionConflict(
                int(record.profile_id), int(record.revision), int(current.revision)
            )
        stored = replace(
            record,
            last_seen_at=now,
            revision=int(current.revision) + 1,
        )
        self._store.objects[key] = stored
        return stored

    def list(self, profile_id: int) -> Sequence[ObjectRecord]:
        return [
            self._store.objects[key]
            for key in sorted(self._store.objects)
            if key[0] == int(profile_id)
        ]

    def delete(
        self, profile_id: int, key: str, *, expected_revision: int
    ) -> None:
        self._require_write()
        cache_key = (int(profile_id), key)
        current = self._store.objects.get(cache_key)
        if current is None:
            raise StorageError(
                f"object {key!r} does not exist", code="STORE_NOT_FOUND"
            )
        if int(current.revision) != int(expected_revision):
            raise RevisionConflict(
                int(profile_id), int(expected_revision), int(current.revision)
            )
        self._store.objects.pop(cache_key, None)


class _UploadRepo(_Writable):
    def find_resumable(
        self, profile_id: int, key: str, sha256: str
    ) -> UploadSession | None:
        for session in sorted(
            self._store.sessions.values(), key=lambda item: int(item.id or 0)
        ):
            if (
                session.profile_id == int(profile_id)
                and session.key == key
                and session.sha256 == sha256
                and session.state in ACTIVE_SESSION_STATES
            ):
                return session
        return None

    def get(self, session_id: int) -> UploadSession | None:
        return self._store.sessions.get(int(session_id))

    def list_active(self, profile_id: int) -> Sequence[UploadSession]:
        return [
            session
            for session in sorted(
                self._store.sessions.values(), key=lambda item: int(item.id or 0)
            )
            if session.profile_id == int(profile_id)
            and session.state in ACTIVE_SESSION_STATES
        ]

    def insert(self, session: UploadSession, *, now: datetime) -> UploadSession:
        self._require_write()
        if int(session.profile_id) not in self._store.profiles:
            raise StorageError("FOREIGN KEY constraint failed", code="STORE_CONFLICT")
        if any(
            existing.upload_id == session.upload_id
            for existing in self._store.sessions.values()
        ):
            raise StorageError(
                "UNIQUE constraint failed: upload_sessions.upload_id",
                code="STORE_CONFLICT",
            )
        if self.find_resumable(
            session.profile_id, session.key, session.sha256
        ) is not None:
            raise StorageError(
                "UNIQUE constraint failed: ux_upload_sessions_resumable",
                code="STORE_CONFLICT",
            )
        session_id = self._store.next_id("session")
        stored = replace(
            session, id=session_id, created_at=now, updated_at=now
        )
        self._store.sessions[session_id] = stored
        return stored

    def update(self, session: UploadSession, *, now: datetime) -> UploadSession:
        self._require_write()
        if session.id is None:
            raise StorageError("session has no id", code="STORE_NOT_FOUND")
        current = self._store.sessions.get(int(session.id))
        if current is None:
            raise StorageError(
                f"session {session.id} does not exist", code="STORE_NOT_FOUND"
            )
        if int(current.revision) != int(session.revision):
            raise RevisionConflict(
                int(session.id), int(session.revision), int(current.revision)
            )
        stored = replace(
            session,
            revision=int(current.revision) + 1,
            created_at=current.created_at,
            updated_at=now,
        )
        self._store.sessions[int(session.id)] = stored
        return stored

    def delete(self, session_id: int, *, expected_revision: int) -> None:
        self._require_write()
        session_id = int(session_id)
        current = self._store.sessions.get(session_id)
        if current is None:
            raise StorageError(
                f"session {session_id} does not exist", code="STORE_NOT_FOUND"
            )
        if int(current.revision) != int(expected_revision):
            raise RevisionConflict(
                session_id, int(expected_revision), int(current.revision)
            )
        self._store.sessions.pop(session_id, None)
        self._store.parts.pop(session_id, None)


class _UploadPartRepo(_Writable):
    def list(self, session_id: int) -> Sequence[UploadPart]:
        return sorted(
            self._store.parts.get(int(session_id), []),
            key=lambda part: int(part.part_number),
        )

    def insert_many(
        self, parts: Sequence[UploadPart], *, now: datetime
    ) -> Sequence[UploadPart]:
        self._require_write()
        inserted: list[UploadPart] = []
        for part in parts:
            session_id = int(part.session_id)
            if session_id not in self._store.sessions:
                raise StorageError(
                    "FOREIGN KEY constraint failed", code="STORE_CONFLICT"
                )
            bucket = self._store.parts.setdefault(session_id, [])
            if any(
                int(existing.part_number) == int(part.part_number)
                for existing in bucket
            ):
                raise StorageError(
                    "UNIQUE constraint failed: upload_parts primary key",
                    code="STORE_CONFLICT",
                )
            stored = replace(part, updated_at=now, revision=int(part.revision))
            bucket.append(stored)
            inserted.append(stored)
        return inserted

    def update(self, part: UploadPart, *, now: datetime) -> UploadPart:
        self._require_write()
        session_id = int(part.session_id)
        bucket = self._store.parts.get(session_id, [])
        current = next(
            (
                candidate
                for candidate in bucket
                if int(candidate.part_number) == int(part.part_number)
            ),
            None,
        )
        if current is None:
            raise StorageError(
                f"part {part.part_number} does not exist", code="STORE_NOT_FOUND"
            )
        if int(current.revision) != int(part.revision):
            raise RevisionConflict(
                session_id, int(part.revision), int(current.revision)
            )
        stored = replace(
            part, revision=int(current.revision) + 1, updated_at=now
        )
        for index, candidate in enumerate(bucket):
            if int(candidate.part_number) == int(part.part_number):
                bucket[index] = stored
                break
        return stored

    def delete(
        self, session_id: int, part_number: int, *, expected_revision: int
    ) -> None:
        self._require_write()
        session_id = int(session_id)
        bucket = self._store.parts.get(session_id, [])
        for index, candidate in enumerate(bucket):
            if int(candidate.part_number) != int(part_number):
                continue
            if int(candidate.revision) != int(expected_revision):
                raise RevisionConflict(
                    session_id, int(expected_revision), int(candidate.revision)
                )
            bucket.pop(index)
            return
        raise StorageError(
            f"part {part_number} does not exist", code="STORE_NOT_FOUND"
        )


def _valid_sha(value: str) -> bool:
    return len(value) == 64 and all(char in _HEX_DIGITS for char in value)


__all__ = [
    "ACTIVE_SESSION_STATES",
    "ALL_ENTRY_STATUSES",
    "FakeClock",
    "FakeConfigStore",
    "FakeEventBus",
    "FakeSyncMapGateway",
    "InMemoryCatalog",
]
