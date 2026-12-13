"""Shared in-memory fakes for the upload/probe/publish tests (task-4 only).

The real ``CatalogStore`` adapter and ``ObjectStorage`` adapter are covered by
their own tests; these fakes implement the frozen ports so the application
layer can be exercised deterministically without sqlite or a network.
"""

from __future__ import annotations

import dataclasses
import hashlib
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Sequence

from bucket_publisher.domain.errors import RevisionConflict
from bucket_publisher.domain.models import (
    BucketProfile,
    ChecksumLevel,
    DriftState,
    EntryStatus,
    MapEntry,
    ObjectRecord,
    ObjectState,
    ProfileCapability,
    UploadPart,
    UploadPartState,
    UploadSession,
    UploadSessionState,
)
from bucket_publisher.ports.object_storage import (
    InvalidPart,
    NoSuchUpload,
    ObjectKey,
    PartPage,
    RemoteObjectMeta,
    RemotePart,
    Sha256,
    StorageCapabilities,
    StorageError,
)
from bucket_publisher.ports.settings import AppConfig, ProbeSettings, UploadSettings


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


class FakeCatalog:
    """Minimal in-memory ``CatalogStore`` implementing the frozen protocols."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._profiles: dict[int, BucketProfile] = {}
        self._capabilities: dict[int, ProfileCapability] = {}
        self._entries: dict[int, MapEntry] = {}
        self._objects: dict[tuple[int, str], ObjectRecord] = {}
        self._sessions: dict[int, UploadSession] = {}
        self._parts: dict[tuple[int, int], UploadPart] = {}
        self._next = {"profile": 1, "entry": 1, "session": 1}

    # -- test helpers --------------------------------------------------
    def add_profile(self, profile: BucketProfile) -> BucketProfile:
        with self._lock:
            profile = dataclasses.replace(profile, id=self._next["profile"])
            self._next["profile"] += 1
            self._profiles[int(profile.id)] = profile
            return profile

    def add_entry(self, entry: MapEntry) -> MapEntry:
        with self._lock:
            entry = dataclasses.replace(
                entry, id=self._next["entry"], revision=1
            )
            self._next["entry"] += 1
            self._entries[int(entry.id)] = entry
            return entry

    def add_session(self, session: UploadSession, parts: Sequence[UploadPart] = ()) -> UploadSession:
        with self._lock:
            session = self._session_insert(session)
            for part in parts:
                self._parts[(int(session.id), part.part_number)] = dataclasses.replace(
                    part, session_id=int(session.id)
                )
            return session

    def parts_for(self, session_id: int) -> tuple[UploadPart, ...]:
        with self._lock:
            return tuple(
                sorted(
                    (part for (sid, _), part in self._parts.items() if sid == session_id),
                    key=lambda part: part.part_number,
                )
            )

    def session(self, session_id: int) -> UploadSession | None:
        with self._lock:
            return self._sessions.get(session_id)

    def object(self, profile_id: int, key: str) -> ObjectRecord | None:
        with self._lock:
            return self._objects.get((profile_id, key))

    def entries(self) -> tuple[MapEntry, ...]:
        with self._lock:
            return tuple(self._entries.values())

    def capability(self, profile_id: int) -> ProfileCapability | None:
        with self._lock:
            return self._capabilities.get(profile_id)

    # -- CatalogStore --------------------------------------------------
    @property
    def schema_version(self) -> int:
        return 1

    @contextmanager
    def read(self) -> Iterator["_FakeSession"]:
        yield _FakeSession(self)

    def write(self, fn: Callable[[Any], Any]) -> Any:
        with self._lock:
            return fn(_FakeSession(self))

    def close(self) -> None:
        return None

    # -- internals -----------------------------------------------------
    def _session_insert(self, session: UploadSession) -> UploadSession:
        stored = dataclasses.replace(session, id=self._next["session"])
        self._next["session"] += 1
        self._sessions[int(stored.id)] = stored
        return stored

    def _delete_session(self, session_id: int) -> None:
        self._sessions.pop(session_id, None)
        for key in [key for key in self._parts if key[0] == session_id]:
            self._parts.pop(key, None)


class _FakeSession:
    def __init__(self, catalog: FakeCatalog) -> None:
        self._catalog = catalog
        self.profiles = _Profiles(catalog)
        self.capabilities = _Capabilities(catalog)
        self.entries = _Entries(catalog)
        self.objects = _Objects(catalog)
        self.uploads = _Uploads(catalog)
        self.upload_parts = _UploadParts(catalog)


class _Profiles:
    def __init__(self, catalog: FakeCatalog) -> None:
        self._catalog = catalog

    def list(self) -> Sequence[BucketProfile]:
        with self._catalog._lock:
            return tuple(self._catalog._profiles.values())

    def get(self, profile_id: int) -> BucketProfile | None:
        with self._catalog._lock:
            return self._catalog._profiles.get(profile_id)

    def find_identity(self, endpoint: str, bucket: str, region: str, path_style: bool):
        with self._catalog._lock:
            for profile in self._catalog._profiles.values():
                if (
                    profile.endpoint == endpoint
                    and profile.bucket == bucket
                    and profile.region == region
                    and profile.path_style == path_style
                ):
                    return profile
        return None

    def insert(self, profile: BucketProfile, *, now: datetime) -> BucketProfile:
        return self._catalog.add_profile(profile)

    def update(self, profile: BucketProfile, *, now: datetime) -> BucketProfile:
        with self._catalog._lock:
            current = self._catalog._profiles[int(profile.id)]
            if profile.revision != current.revision:
                raise RevisionConflict(int(profile.id), profile.revision, current.revision)
            updated = dataclasses.replace(
                profile, revision=current.revision + 1, updated_at=now
            )
            self._catalog._profiles[int(profile.id)] = updated
            return updated

    def delete(self, profile_id: int, *, expected_revision: int) -> None:
        with self._catalog._lock:
            current = self._catalog._profiles.get(profile_id)
            if current is None:
                return
            if current.revision != expected_revision:
                raise RevisionConflict(profile_id, expected_revision, current.revision)
            self._catalog._profiles.pop(profile_id, None)


class _Capabilities:
    def __init__(self, catalog: FakeCatalog) -> None:
        self._catalog = catalog

    def get(self, profile_id: int) -> ProfileCapability | None:
        with self._catalog._lock:
            return self._catalog._capabilities.get(profile_id)

    def replace(
        self, capability: ProfileCapability, *, expected_revision: int | None
    ) -> ProfileCapability:
        with self._catalog._lock:
            current = self._catalog._capabilities.get(capability.profile_id)
            actual = current.revision if current is not None else None
            if expected_revision != actual:
                raise RevisionConflict(
                    capability.profile_id,
                    expected_revision if expected_revision is not None else 0,
                    actual if actual is not None else 0,
                )
            stored = dataclasses.replace(
                capability, revision=(actual + 1 if actual is not None else 1)
            )
            self._catalog._capabilities[capability.profile_id] = stored
            return stored


class _Entries:
    def __init__(self, catalog: FakeCatalog) -> None:
        self._catalog = catalog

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
        with self._catalog._lock:
            values = [
                entry
                for entry in self._catalog._entries.values()
                if entry.profile_id == profile_id
                and (status is None or entry.status is status)
                and (sync is None or entry.sync is sync)
                and (search is None or search in entry.key)
            ]
        values.sort(key=lambda entry: entry.id or 0)
        return tuple(values[offset : offset + limit])

    def get(self, entry_id: int) -> MapEntry | None:
        with self._catalog._lock:
            return self._catalog._entries.get(entry_id)

    def find_by_key(self, profile_id: int, key: str) -> Sequence[MapEntry]:
        with self._catalog._lock:
            return tuple(
                entry
                for entry in self._catalog._entries.values()
                if entry.profile_id == profile_id and entry.key == key
            )

    def insert(self, entry: MapEntry, *, now: datetime) -> MapEntry:
        return self._catalog.add_entry(entry)

    def update(self, entry: MapEntry, *, now: datetime) -> MapEntry:
        with self._catalog._lock:
            current = self._catalog._entries[int(entry.id)]
            if entry.revision != current.revision:
                raise RevisionConflict(int(entry.id), entry.revision, current.revision)
            updated = dataclasses.replace(
                entry, revision=current.revision + 1, updated_at=now
            )
            self._catalog._entries[int(entry.id)] = updated
            return updated

    def delete(self, entry_id: int, *, expected_revision: int) -> None:
        with self._catalog._lock:
            current = self._catalog._entries.get(entry_id)
            if current is None:
                return
            if current.revision != expected_revision:
                raise RevisionConflict(entry_id, expected_revision, current.revision)
            self._catalog._entries.pop(entry_id, None)

    def delete_many(self, entries: Sequence[MapEntry]) -> None:
        for entry in entries:
            self.delete(int(entry.id), expected_revision=entry.revision)

    def delete_for_profile(self, profile_id: int) -> None:
        with self._catalog._lock:
            for key in [
                key
                for key, entry in self._catalog._entries.items()
                if entry.profile_id == profile_id
            ]:
                self._catalog._entries.pop(key, None)

    def mark_reexported(
        self, entries: Sequence[MapEntry], *, now: datetime
    ) -> Sequence[MapEntry]:
        updated = []
        for entry in entries:
            updated.append(
                self.update(
                    dataclasses.replace(entry, needs_reexport=False), now=now
                )
            )
        return tuple(updated)

    def counts(self, profile_id: int) -> dict[EntryStatus, int]:
        counts: dict[EntryStatus, int] = {}
        with self._catalog._lock:
            for entry in self._catalog._entries.values():
                if entry.profile_id == profile_id:
                    counts[entry.status] = counts.get(entry.status, 0) + 1
        return counts


class _Objects:
    def __init__(self, catalog: FakeCatalog) -> None:
        self._catalog = catalog

    def get(self, profile_id: int, key: str) -> ObjectRecord | None:
        with self._catalog._lock:
            return self._catalog._objects.get((profile_id, key))

    def list(self, profile_id: int) -> Sequence[ObjectRecord]:
        with self._catalog._lock:
            return tuple(
                record
                for (pid, _), record in self._catalog._objects.items()
                if pid == profile_id
            )

    def insert(self, record: ObjectRecord, *, now: datetime) -> ObjectRecord:
        with self._catalog._lock:
            key = (record.profile_id, record.key)
            if key in self._catalog._objects:
                raise RevisionConflict(record.profile_id, 0, 1)
            stored = dataclasses.replace(record, revision=1, last_seen_at=now)
            self._catalog._objects[key] = stored
            return stored

    def update(self, record: ObjectRecord, *, now: datetime) -> ObjectRecord:
        with self._catalog._lock:
            key = (record.profile_id, record.key)
            current = self._catalog._objects.get(key)
            if current is None:
                raise RevisionConflict(record.profile_id, record.revision, 0)
            if record.revision != current.revision:
                raise RevisionConflict(
                    record.profile_id, record.revision, current.revision
                )
            stored = dataclasses.replace(
                record, revision=current.revision + 1, last_seen_at=now
            )
            self._catalog._objects[key] = stored
            return stored

    def delete(
        self, profile_id: int, key: str, *, expected_revision: int
    ) -> None:
        with self._catalog._lock:
            current = self._catalog._objects.get((profile_id, key))
            if current is None:
                return
            if current.revision != expected_revision:
                raise RevisionConflict(
                    profile_id, expected_revision, current.revision
                )
            self._catalog._objects.pop((profile_id, key), None)


_ACTIVE_STATES = {
    UploadSessionState.PENDING,
    UploadSessionState.UPLOADING,
    UploadSessionState.COMPLETING,
}


class _Uploads:
    def __init__(self, catalog: FakeCatalog) -> None:
        self._catalog = catalog

    def find_resumable(self, profile_id: int, key: str, sha256: str) -> UploadSession | None:
        with self._catalog._lock:
            for session in self._catalog._sessions.values():
                if (
                    session.profile_id == profile_id
                    and session.key == key
                    and session.sha256 == sha256
                    and session.state in _ACTIVE_STATES
                ):
                    return session
        return None

    def get(self, session_id: int) -> UploadSession | None:
        with self._catalog._lock:
            return self._catalog._sessions.get(session_id)

    def list_active(self, profile_id: int) -> Sequence[UploadSession]:
        with self._catalog._lock:
            return tuple(
                session
                for session in self._catalog._sessions.values()
                if session.profile_id == profile_id and session.state in _ACTIVE_STATES
            )

    def insert(self, session: UploadSession, *, now: datetime) -> UploadSession:
        return self._catalog._session_insert(
            dataclasses.replace(session, revision=1)
        )

    def update(self, session: UploadSession, *, now: datetime) -> UploadSession:
        with self._catalog._lock:
            current = self._catalog._sessions.get(int(session.id))
            if current is None:
                raise RevisionConflict(int(session.id), session.revision, 0)
            if session.revision != current.revision:
                raise RevisionConflict(
                    int(session.id), session.revision, current.revision
                )
            stored = dataclasses.replace(
                session, revision=current.revision + 1, updated_at=now
            )
            self._catalog._sessions[int(session.id)] = stored
            return stored

    def delete(self, session_id: int, *, expected_revision: int) -> None:
        with self._catalog._lock:
            current = self._catalog._sessions.get(session_id)
            if current is None:
                return
            if current.revision != expected_revision:
                raise RevisionConflict(
                    session_id, expected_revision, current.revision
                )
            self._catalog._delete_session(session_id)


class _UploadParts:
    def __init__(self, catalog: FakeCatalog) -> None:
        self._catalog = catalog

    def list(self, session_id: int) -> Sequence[UploadPart]:
        return self._catalog.parts_for(session_id)

    def insert_many(
        self, parts: Sequence[UploadPart], *, now: datetime
    ) -> Sequence[UploadPart]:
        stored = []
        with self._catalog._lock:
            for part in parts:
                key = (part.session_id, part.part_number)
                if key in self._catalog._parts:
                    raise RevisionConflict(part.session_id, 0, 1)
                row = dataclasses.replace(part, revision=1, updated_at=now)
                self._catalog._parts[key] = row
                stored.append(row)
        return tuple(stored)

    def update(self, part: UploadPart, *, now: datetime) -> UploadPart:
        with self._catalog._lock:
            key = (part.session_id, part.part_number)
            current = self._catalog._parts.get(key)
            if current is None:
                raise RevisionConflict(part.session_id, part.revision, 0)
            if part.revision != current.revision:
                raise RevisionConflict(
                    part.session_id, part.revision, current.revision
                )
            stored = dataclasses.replace(
                part, revision=current.revision + 1, updated_at=now
            )
            self._catalog._parts[key] = stored
            return stored

    def delete(
        self, session_id: int, part_number: int, *, expected_revision: int
    ) -> None:
        with self._catalog._lock:
            key = (session_id, part_number)
            current = self._catalog._parts.get(key)
            if current is None:
                return
            if current.revision != expected_revision:
                raise RevisionConflict(
                    session_id, expected_revision, current.revision
                )
            self._catalog._parts.pop(key, None)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


@dataclass
class StorageCall:
    operation: str
    key: str
    part_number: int | None = None
    length: int = 0
    sha256: str | None = None
    upload_id: str | None = None


class FakeObjectStorage:
    """In-memory ``ObjectStorage`` with optional fault/gate injection."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.objects: dict[str, RemoteObjectMeta] = {}
        self.uploads: dict[str, dict[str, Any]] = {}
        self.calls: list[StorageCall] = []
        self._next_upload = 1
        self.page_size = 1000
        self.part_delay = 0.0
        self.in_flight = 0
        self.max_in_flight = 0
        self.fail_upload_part: dict[int, list[BaseException]] = {}
        self.fail_create: list[BaseException] = []
        self.fail_list_parts: list[BaseException] = []
        self.fail_complete: list[BaseException] = []
        self.fail_put: list[BaseException] = []
        self.fail_abort: list[BaseException] = []
        self.probe_capabilities = StorageCapabilities(
            s3_standard=True,
            sha256_single_put=True,
            sha256_multipart_part=True,
            multipart=True,
            probe_version=1,
            probed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        self.probe_error: BaseException | None = None
        self.probe_calls = 0
        self.probe_tier_calls: list[int] = []
        self.part_gate: threading.Event | None = None
        self.part_started = threading.Event()

    # -- helpers -------------------------------------------------------
    def calls_for(self, operation: str) -> list[StorageCall]:
        with self._lock:
            return [call for call in self.calls if call.operation == operation]

    def _record(self, call: StorageCall) -> None:
        with self._lock:
            self.calls.append(call)

    def _raise(self, bucket: list[BaseException], where: str) -> None:
        with self._lock:
            if bucket:
                raise bucket.pop(0)

    def add_completed_object(
        self,
        key: str,
        *,
        size: int,
        sha256: str | None,
        checksum_level: ChecksumLevel = ChecksumLevel.FULL_OBJECT,
        etag: str | None = "etag",
    ) -> RemoteObjectMeta:
        meta = RemoteObjectMeta(
            key=ObjectKey(key),
            size=size,
            etag=etag,
            sha256=Sha256(sha256) if sha256 else None,
            checksum_level=checksum_level,
            content_type="application/octet-stream",
            last_modified=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        with self._lock:
            self.objects[key] = meta
        return meta

    # -- port ----------------------------------------------------------
    def probe(self) -> StorageCapabilities:
        self.probe_calls += 1
        if self.probe_error is not None:
            raise self.probe_error
        return self.probe_capabilities

    def probe_tier(self, tier: int) -> StorageCapabilities:
        self.probe_tier_calls.append(tier)
        return self.probe()

    def head_or_none(self, key: ObjectKey) -> RemoteObjectMeta | None:
        with self._lock:
            return self.objects.get(str(key))

    def list(self, prefix: str = "", after: str | None = None, limit: int = 1000):
        with self._lock:
            keys = sorted(self.objects)
        if prefix:
            keys = [key for key in keys if key.startswith(prefix)]
        if after is not None:
            keys = [key for key in keys if key > after]
        return [self.objects[key] for key in keys[:limit]]

    def put_object(self, key: ObjectKey, src, *, length, sha256, content_type):
        self._record(
            StorageCall(
                "put_object",
                str(key),
                length=length,
                sha256=str(sha256) if sha256 else None,
            )
        )
        self._raise(self.fail_put, "put_object")
        data = _read_source(src)
        if len(data) != length:
            raise StorageError(f"body length {len(data)} != {length}")
        meta = RemoteObjectMeta(
            key=ObjectKey(str(key)),
            size=length,
            etag=f"etag-{length}",
            sha256=Sha256(str(sha256)) if sha256 else None,
            checksum_level=ChecksumLevel.FULL_OBJECT if sha256 else ChecksumLevel.NONE,
            content_type=content_type,
            last_modified=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        with self._lock:
            self.objects[str(key)] = meta
        return meta

    def create_multipart(self, key: ObjectKey, *, content_type: str, checksum: bool) -> str:
        self._raise(self.fail_create, "create_multipart")
        with self._lock:
            upload_id = f"upload-{self._next_upload}"
            self._next_upload += 1
            self.uploads[upload_id] = {
                "key": str(key),
                "parts": {},
                "checksum": checksum,
                "completed": False,
            }
            self._record(
                StorageCall("create_multipart", str(key), upload_id=upload_id)
            )
            return upload_id

    def upload_part(self, key, upload_id, part_number, src, *, length, sha256):
        call = StorageCall(
            "upload_part", str(key), part_number=part_number, length=length,
            sha256=str(sha256) if sha256 else None, upload_id=upload_id,
        )
        with self._lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            self.part_started.set()
            self.calls.append(call)
        try:
            self._raise(self.fail_upload_part.get(part_number, []), "upload_part")
            if self.part_delay:
                import time

                time.sleep(self.part_delay)
            if self.part_gate is not None:
                self.part_gate.wait(5.0)
            data = _read_source(src)
            if len(data) != length:
                raise StorageError(f"part body length {len(data)} != {length}")
            with self._lock:
                upload = self.uploads.get(upload_id)
                if upload is None or upload["completed"]:
                    raise NoSuchUpload("unknown upload")
                if upload["key"] != str(key):
                    raise NoSuchUpload("upload belongs to another key")
                part = RemotePart(
                    part_number=int(part_number),
                    etag=f"etag-{part_number}-{length}",
                    checksum_sha256=Sha256(str(sha256)) if sha256 else None,
                    size=int(length),
                )
                upload["parts"][int(part_number)] = part
                return part
        finally:
            with self._lock:
                self.in_flight -= 1

    def list_parts(self, key, upload_id, marker=None):
        self._raise(self.fail_list_parts, "list_parts")
        self._record(StorageCall("list_parts", str(key), upload_id=upload_id))
        with self._lock:
            upload = self.uploads.get(upload_id)
            if upload is None:
                raise NoSuchUpload("unknown upload")
            numbers = sorted(upload["parts"])
        start = int(marker) if marker is not None else 0
        remaining = [number for number in numbers if number > start]
        page_numbers = remaining[: self.page_size]
        parts = tuple(upload["parts"][number] for number in page_numbers)
        truncated = len(remaining) > len(page_numbers)
        next_marker = str(page_numbers[-1]) if truncated and page_numbers else None
        return PartPage(parts=parts, is_truncated=truncated, next_marker=next_marker)

    def complete(self, key, upload_id, parts):
        self._raise(self.fail_complete, "complete_multipart")
        with self._lock:
            upload = self.uploads.get(upload_id)
            if upload is None:
                raise NoSuchUpload("unknown upload")
            numbers = [int(part.part_number) for part in parts]
            if numbers != list(range(1, len(numbers) + 1)):
                raise InvalidPart("part order is not contiguous from 1")
            for part in parts:
                remote = upload["parts"].get(int(part.part_number))
                if remote is None or (part.etag and remote.etag != part.etag):
                    raise InvalidPart("part mismatch")
            digests = []
            for part in parts:
                digest = part.checksum_sha256 or upload["parts"][int(part.part_number)].checksum_sha256
                if digest:
                    digests.append(bytes.fromhex(str(digest)))
            size = sum(int(part.size) for part in parts)
            checksum = (
                hashlib.sha256(b"".join(digests)).hexdigest() if digests else None
            )
            meta = RemoteObjectMeta(
                key=ObjectKey(str(key)),
                size=size,
                etag=f"etag-multipart-{upload_id}",
                sha256=Sha256(checksum) if checksum else None,
                checksum_level=ChecksumLevel.COMPOSITE if checksum else ChecksumLevel.NONE,
                content_type="application/octet-stream",
                last_modified=datetime(2026, 1, 1, tzinfo=timezone.utc),
            )
            self.objects[str(key)] = meta
            upload["completed"] = True
            self._record(StorageCall("complete", str(key), upload_id=upload_id))
            return meta

    def abort(self, key, upload_id):
        self._raise(self.fail_abort, "abort")
        with self._lock:
            upload = self.uploads.get(upload_id)
            if upload is None:
                raise NoSuchUpload("unknown upload")
            upload["completed"] = True
            self._record(StorageCall("abort", str(key), upload_id=upload_id))


def _read_source(src: Any) -> bytes:
    reader = src.open(0, src.size)
    try:
        return reader.read()
    finally:
        close = getattr(reader, "close", None)
        if callable(close):
            close()


# ---------------------------------------------------------------------------
# Config / clock / bus
# ---------------------------------------------------------------------------


class FakeConfigStore:
    def __init__(self, upload: UploadSettings | None = None, probe=None) -> None:
        self._config = AppConfig(
            upload=upload or UploadSettings(),
            probe=probe or ProbeSettings(),
        )

    @property
    def config(self) -> AppConfig:
        return self._config

    def load(self) -> AppConfig:
        return self._config

    def save(self, config: AppConfig) -> None:
        self._config = config

    def set_active_profile(self, profile_id: int | None) -> None:
        self._config = self._config.with_active_profile(profile_id)

    def set_export_result(self, *, path: str, sha256: str, at: datetime) -> None:
        return None

    def path(self) -> str:
        return "<memory>"


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        self._monotonic = 0.0
        self.step = 0.2

    def now(self) -> datetime:
        return self._now

    def monotonic(self) -> float:
        value = self._monotonic
        self._monotonic += self.step
        return value

    def advance(self, seconds: float) -> None:
        self._now = self._now + __import__("datetime").timedelta(seconds=seconds)
        self._monotonic += seconds


class FakeBus:
    def __init__(self) -> None:
        self.events: list[object] = []
        self._lock = threading.Lock()

    def publish(self, event: object) -> None:
        with self._lock:
            self.events.append(event)

    def subscribe(self, kind: object, handler: Callable[[Any], None]):
        class _Subscription:
            def cancel(self) -> None:
                return None

        return _Subscription()

    def of_type(self, kind: type) -> list[Any]:
        with self._lock:
            return [event for event in self.events if isinstance(event, kind)]


def make_upload_settings(**overrides: Any) -> UploadSettings:
    defaults = dict(
        single_put_threshold=1024 * 1024,
        part_size=16 * 1024 * 1024,
        max_parts=10_000,
        max_parts_in_flight=2,
        max_concurrent_jobs=1,
        retry_base=0.01,
        retry_cap=0.05,
        max_attempts_per_part=2,
        circuit_failures=5,
        job_retry_budget=50,
        connect_timeout=10.0,
        read_timeout_floor=900.0,
        session_ttl=7 * 24 * 3600,
        progress_hz=10.0,
    )
    defaults.update(overrides)
    return UploadSettings(**defaults)
