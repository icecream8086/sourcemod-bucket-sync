"""ORM implementations of the six ``ports.catalog`` repositories (v2).

Everything here is SQLAlchemy 2.0 ORM: ``select()``/``insert()``/``delete()``
expressions against mapped classes, never SQL strings.  Optimistic locking is
enforced explicitly (caller's expected revision vs. the loaded row) *and* by the
mapper's ``version_id_col``, which appends ``WHERE revision = :loaded`` to every
``UPDATE``/``DELETE``.

The adapter boundary also owns the value conversions: datetimes are stored as
epoch milliseconds, ``StrEnum`` members as ``TEXT`` and booleans as ``0/1``.
"""

from __future__ import annotations

import functools
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Sequence, TypeVar

import sqlalchemy.exc as sa_exc
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from ...domain.errors import RevisionConflict, StorageError
from ...domain.models import (
    BucketProfile,
    ChecksumLevel,
    DriftState,
    EntryOrigin,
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
from .orm import (
    ACTIVE_SESSION_STATES,
    EntryRow,
    ObjectRow,
    ProfileCapabilityDegradedRow,
    ProfileCapabilityRow,
    ProfileRow,
    UploadPartRow,
    UploadSessionRow,
)

F = TypeVar("F", bound=Callable[..., Any])

_ALL_ENTRY_STATUSES: tuple[EntryStatus, ...] = (
    EntryStatus.DRAFT,
    EntryStatus.UPLOADED,
    EntryStatus.FAILED,
    EntryStatus.DISABLED,
)


# --------------------------------------------------------------------------- #
# boundary conversions: datetime <-> epoch ms, enum <-> TEXT, bool <-> 0/1
# --------------------------------------------------------------------------- #
def to_ms(value: datetime | None) -> int | None:
    """Convert a domain datetime (UTC) to epoch milliseconds."""
    if value is None:
        return None
    moment = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() * 1000)


def from_ms(value: int | None) -> datetime | None:
    """Convert epoch milliseconds back to an aware UTC datetime."""
    if value is None:
        return None
    return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _flag(value: bool | int) -> int:
    return 1 if value else 0


def to_storage_error(exc: BaseException) -> StorageError:
    """Map a SQLAlchemy/driver failure to ``StorageError`` with a stable code."""
    if isinstance(exc, StorageError):
        return exc
    if isinstance(exc, StaleDataError):
        return StorageError(str(exc), code="STORE_STALE", cause=exc)
    if isinstance(exc, sa_exc.IntegrityError):
        return StorageError(str(exc), code="STORE_CONFLICT", cause=exc)
    if isinstance(exc, sa_exc.OperationalError):
        message = str(exc).lower()
        code = "STORE_BUSY" if ("locked" in message or "busy" in message) else "STORE_IO"
        return StorageError(str(exc), code=code, cause=exc)
    if isinstance(exc, sa_exc.SQLAlchemyError):
        return StorageError(str(exc), code="STORE_IO", cause=exc)
    return StorageError(str(exc), code="STORE_IO", cause=exc)


def translate_errors(method: F) -> F:
    """Decorator: ORM/driver failures become :class:`StorageError`."""

    @functools.wraps(method)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return method(*args, **kwargs)
        except (StorageError, RevisionConflict):
            raise
        except sa_exc.SQLAlchemyError as exc:
            raise to_storage_error(exc) from exc

    return wrapper  # type: ignore[return-value]


def _expect(entity_id: int, expected: int, actual: int) -> None:
    if int(expected) != int(actual):
        raise RevisionConflict(int(entity_id), int(expected), int(actual))


def _require(
    session: Session, model: type, primary_key: Any, *, what: str
) -> Any:
    row = session.get(model, primary_key)
    if row is None:
        raise StorageError(
            f"{what} {primary_key!r} does not exist", code="STORE_NOT_FOUND"
        )
    return row


# --------------------------------------------------------------------------- #
# ORM row -> domain entity
# --------------------------------------------------------------------------- #
def profile_from_row(row: ProfileRow) -> BucketProfile:
    return BucketProfile(
        name=row.name,
        endpoint=row.endpoint,
        region=row.region,
        bucket=row.bucket,
        path_style=bool(row.path_style),
        created_at=from_ms(row.created_at),
        updated_at=from_ms(row.updated_at),
        revision=int(row.revision),
        id=int(row.id),
    )


def capability_from_row(
    row: ProfileCapabilityRow, codes: Sequence[str]
) -> ProfileCapability:
    return ProfileCapability(
        profile_id=int(row.profile_id),
        probed_at=from_ms(row.probed_at),
        s3_standard=bool(row.s3_standard),
        sha256_single_put=bool(row.sha256_single_put),
        sha256_multipart_part=bool(row.sha256_multipart_part),
        multipart=bool(row.multipart),
        probe_version=int(row.probe_version),
        degraded_codes=tuple(str(code) for code in codes),
        revision=int(row.revision),
    )


def entry_from_row(row: EntryRow) -> MapEntry:
    return MapEntry(
        profile_id=int(row.profile_id),
        key=row.key,
        dest=row.dest,
        sync=bool(row.sync),
        sha256=row.sha256,
        local_path=row.local_path,
        size=row.size,
        origin=EntryOrigin(row.origin),
        status=EntryStatus(row.status),
        revision=int(row.revision),
        needs_reexport=bool(row.needs_reexport),
        created_at=from_ms(row.created_at),
        updated_at=from_ms(row.updated_at),
        id=int(row.id),
    )


def object_from_row(row: ObjectRow) -> ObjectRecord:
    return ObjectRecord(
        profile_id=int(row.profile_id),
        key=row.key,
        size=row.size,
        etag=row.etag,
        checksum_sha256=row.checksum_sha256,
        checksum_level=ChecksumLevel(row.checksum_level),
        last_modified=from_ms(row.last_modified),
        last_seen_at=from_ms(row.last_seen_at),
        state=ObjectState(row.state),
        drift=DriftState(row.drift),
        revision=int(row.revision),
    )


def session_from_row(row: UploadSessionRow) -> UploadSession:
    return UploadSession(
        profile_id=int(row.profile_id),
        key=row.key,
        size=int(row.size),
        sha256=row.sha256,
        upload_id=row.upload_id,
        part_size=int(row.part_size),
        state=UploadSessionState(row.state),
        attempts=int(row.attempts),
        created_at=from_ms(row.created_at),
        updated_at=from_ms(row.updated_at),
        revision=int(row.revision),
        id=int(row.id),
    )


def part_from_row(row: UploadPartRow) -> UploadPart:
    return UploadPart(
        session_id=int(row.session_id),
        part_number=int(row.part_number),
        size=int(row.size),
        etag=row.etag,
        checksum_sha256=row.checksum_sha256,
        state=UploadPartState(row.state),
        updated_at=from_ms(row.updated_at),
        revision=int(row.revision),
    )


# --------------------------------------------------------------------------- #
# repositories
# --------------------------------------------------------------------------- #
class ProfileRepositoryImpl:
    """``ports.catalog.ProfileRepository`` (optimistic update/delete)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @translate_errors
    def list(self) -> Sequence[BucketProfile]:
        rows = self._session.scalars(
            select(ProfileRow).order_by(ProfileRow.id)
        ).all()
        return [profile_from_row(row) for row in rows]

    @translate_errors
    def get(self, profile_id: int) -> BucketProfile | None:
        row = self._session.get(ProfileRow, profile_id)
        return None if row is None else profile_from_row(row)

    @translate_errors
    def find_identity(
        self, endpoint: str, bucket: str, region: str, path_style: bool
    ) -> BucketProfile | None:
        row = self._session.scalars(
            select(ProfileRow).where(
                ProfileRow.endpoint == endpoint,
                ProfileRow.bucket == bucket,
                ProfileRow.region == region,
                ProfileRow.path_style == _flag(path_style),
            )
        ).first()
        return None if row is None else profile_from_row(row)

    @translate_errors
    def insert(self, profile: BucketProfile, *, now: datetime) -> BucketProfile:
        stamp = to_ms(now)
        row = ProfileRow(
            name=profile.name,
            endpoint=profile.endpoint,
            region=profile.region,
            bucket=profile.bucket,
            path_style=_flag(profile.path_style),
            created_at=stamp,
            updated_at=stamp,
            revision=1,
        )
        self._session.add(row)
        self._session.flush()
        return profile_from_row(row)

    @translate_errors
    def update(self, profile: BucketProfile, *, now: datetime) -> BucketProfile:
        if profile.id is None:
            raise StorageError("profile has no id", code="STORE_NOT_FOUND")
        row = _require(self._session, ProfileRow, profile.id, what="profile")
        _expect(profile.id, profile.revision, row.revision)
        row.name = profile.name
        row.endpoint = profile.endpoint
        row.region = profile.region
        row.bucket = profile.bucket
        row.path_style = _flag(profile.path_style)
        row.updated_at = to_ms(now)
        self._session.flush()
        return profile_from_row(row)

    @translate_errors
    def delete(self, profile_id: int, *, expected_revision: int) -> None:
        row = _require(self._session, ProfileRow, profile_id, what="profile")
        _expect(profile_id, expected_revision, row.revision)
        self._session.delete(row)
        self._session.flush()


class CapabilityRepositoryImpl:
    """``ports.catalog.CapabilityRepository`` (replace snapshot + degraded rows)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @translate_errors
    def get(self, profile_id: int) -> ProfileCapability | None:
        row = self._session.get(ProfileCapabilityRow, profile_id)
        if row is None:
            return None
        codes = self._session.scalars(
            select(ProfileCapabilityDegradedRow.code)
            .where(ProfileCapabilityDegradedRow.profile_id == profile_id)
            .order_by(ProfileCapabilityDegradedRow.code)
        ).all()
        return capability_from_row(row, codes)

    @translate_errors
    def replace(
        self, capability: ProfileCapability, *, expected_revision: int | None
    ) -> ProfileCapability:
        row = self._session.get(ProfileCapabilityRow, capability.profile_id)
        if row is None:
            if expected_revision is not None:
                # Caller expected an existing snapshot; there is none.
                raise RevisionConflict(
                    capability.profile_id, int(expected_revision), 0
                )
            row = ProfileCapabilityRow(
                profile_id=capability.profile_id,
                probe_version=int(capability.probe_version),
                probed_at=to_ms(capability.probed_at),
                s3_standard=_flag(capability.s3_standard),
                sha256_single_put=_flag(capability.sha256_single_put),
                sha256_multipart_part=_flag(capability.sha256_multipart_part),
                multipart=_flag(capability.multipart),
                revision=1,
            )
            self._session.add(row)
        else:
            if expected_revision is None:
                # Caller expected no row yet, but one exists.
                raise RevisionConflict(capability.profile_id, 0, int(row.revision))
            _expect(capability.profile_id, expected_revision, row.revision)
            row.probe_version = int(capability.probe_version)
            row.probed_at = to_ms(capability.probed_at)
            row.s3_standard = _flag(capability.s3_standard)
            row.sha256_single_put = _flag(capability.sha256_single_put)
            row.sha256_multipart_part = _flag(capability.sha256_multipart_part)
            row.multipart = _flag(capability.multipart)
        self._session.flush()
        # Old degraded rows never linger: delete them, then insert the snapshot.
        self._session.execute(
            delete(ProfileCapabilityDegradedRow).where(
                ProfileCapabilityDegradedRow.profile_id == capability.profile_id
            )
        )
        for code in capability.degraded_codes:
            self._session.add(
                ProfileCapabilityDegradedRow(
                    profile_id=capability.profile_id, code=str(code)
                )
            )
        self._session.flush()
        return ProfileCapability(
            profile_id=capability.profile_id,
            probed_at=from_ms(row.probed_at),
            s3_standard=bool(row.s3_standard),
            sha256_single_put=bool(row.sha256_single_put),
            sha256_multipart_part=bool(row.sha256_multipart_part),
            multipart=bool(row.multipart),
            probe_version=int(row.probe_version),
            degraded_codes=tuple(
                sorted(str(code) for code in capability.degraded_codes)
            ),
            revision=int(row.revision),
        )


class EntryRepositoryImpl:
    """``ports.catalog.EntryRepository`` (filters, counts, optimistic writes)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @translate_errors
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
        statement = select(EntryRow).where(EntryRow.profile_id == profile_id)
        if status is not None:
            statement = statement.where(EntryRow.status == EntryStatus(status).value)
        if sync is not None:
            statement = statement.where(EntryRow.sync == _flag(sync))
        if search:
            statement = statement.where(
                or_(
                    EntryRow.key.contains(search, autoescape=True),
                    EntryRow.dest.contains(search, autoescape=True),
                )
            )
        statement = (
            statement.order_by(EntryRow.id)
            .limit(max(0, int(limit)))
            .offset(max(0, int(offset)))
        )
        rows = self._session.scalars(statement).all()
        return [entry_from_row(row) for row in rows]

    @translate_errors
    def get(self, entry_id: int) -> MapEntry | None:
        row = self._session.get(EntryRow, entry_id)
        return None if row is None else entry_from_row(row)

    @translate_errors
    def find_by_key(self, profile_id: int, key: str) -> Sequence[MapEntry]:
        rows = self._session.scalars(
            select(EntryRow)
            .where(EntryRow.profile_id == profile_id, EntryRow.key == key)
            .order_by(EntryRow.id)
        ).all()
        return [entry_from_row(row) for row in rows]

    @translate_errors
    def insert(self, entry: MapEntry, *, now: datetime) -> MapEntry:
        stamp = to_ms(now)
        row = EntryRow(
            profile_id=entry.profile_id,
            key=entry.key,
            dest=entry.dest,
            sync=_flag(entry.sync),
            sha256=entry.sha256,
            local_path=entry.local_path,
            size=entry.size,
            origin=EntryOrigin(entry.origin).value,
            status=EntryStatus(entry.status).value,
            revision=1,
            needs_reexport=_flag(entry.needs_reexport),
            created_at=stamp,
            updated_at=stamp,
        )
        self._session.add(row)
        self._session.flush()
        return entry_from_row(row)

    @translate_errors
    def update(self, entry: MapEntry, *, now: datetime) -> MapEntry:
        if entry.id is None:
            raise StorageError("entry has no id", code="STORE_NOT_FOUND")
        row = _require(self._session, EntryRow, entry.id, what="entry")
        _expect(entry.id, entry.revision, row.revision)
        row.key = entry.key
        row.dest = entry.dest
        row.sync = _flag(entry.sync)
        row.sha256 = entry.sha256
        row.local_path = entry.local_path
        row.size = entry.size
        row.origin = EntryOrigin(entry.origin).value
        row.status = EntryStatus(entry.status).value
        row.needs_reexport = _flag(entry.needs_reexport)
        row.updated_at = to_ms(now)
        self._session.flush()
        return entry_from_row(row)

    @translate_errors
    def delete(self, entry_id: int, *, expected_revision: int) -> None:
        row = _require(self._session, EntryRow, entry_id, what="entry")
        _expect(entry_id, expected_revision, row.revision)
        self._session.delete(row)
        self._session.flush()

    @translate_errors
    def delete_many(self, entries: Sequence[MapEntry]) -> None:
        for entry in entries:
            if entry.id is None:
                raise StorageError("entry has no id", code="STORE_NOT_FOUND")
            row = _require(self._session, EntryRow, entry.id, what="entry")
            _expect(entry.id, entry.revision, row.revision)
            self._session.delete(row)
        self._session.flush()

    @translate_errors
    def mark_reexported(
        self, entries: Sequence[MapEntry], *, now: datetime
    ) -> Sequence[MapEntry]:
        stamp = to_ms(now)
        rows: list[EntryRow] = []
        for entry in entries:
            if entry.id is None:
                raise StorageError("entry has no id", code="STORE_NOT_FOUND")
            row = _require(self._session, EntryRow, entry.id, what="entry")
            _expect(entry.id, entry.revision, row.revision)
            row.needs_reexport = 0
            row.updated_at = stamp
            rows.append(row)
        self._session.flush()
        return [entry_from_row(row) for row in rows]

    @translate_errors
    def counts(self, profile_id: int) -> Mapping[EntryStatus, int]:
        rows = self._session.execute(
            select(EntryRow.status, func.count())
            .where(EntryRow.profile_id == profile_id)
            .group_by(EntryRow.status)
        ).all()
        result: dict[EntryStatus, int] = {status: 0 for status in _ALL_ENTRY_STATUSES}
        for status_value, amount in rows:
            result[EntryStatus(str(status_value))] = int(amount)
        return result


class ObjectRepositoryImpl:
    """``ports.catalog.ObjectRepository``: cache rows with explicit insert/update."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @translate_errors
    def get(self, profile_id: int, key: str) -> ObjectRecord | None:
        row = self._session.get(ObjectRow, (profile_id, key))
        return None if row is None else object_from_row(row)

    @translate_errors
    def list(self, profile_id: int) -> Sequence[ObjectRecord]:
        rows = self._session.scalars(
            select(ObjectRow)
            .where(ObjectRow.profile_id == profile_id)
            .order_by(ObjectRow.key)
        ).all()
        return [object_from_row(row) for row in rows]

    @translate_errors
    def insert(self, record: ObjectRecord, *, now: datetime) -> ObjectRecord:
        seen_at = record.last_seen_at if record.last_seen_at is not None else now
        row = ObjectRow(
            profile_id=record.profile_id,
            key=record.key,
            size=record.size,
            etag=record.etag,
            checksum_sha256=record.checksum_sha256,
            checksum_level=ChecksumLevel(record.checksum_level).value,
            last_modified=to_ms(record.last_modified),
            last_seen_at=to_ms(seen_at),
            state=ObjectState(record.state).value,
            drift=DriftState(record.drift).value,
            revision=1,
        )
        self._session.add(row)
        self._session.flush()
        return object_from_row(row)

    @translate_errors
    def update(self, record: ObjectRecord, *, now: datetime) -> ObjectRecord:
        row = _require(
            self._session,
            ObjectRow,
            (record.profile_id, record.key),
            what="object",
        )
        _expect(record.profile_id, record.revision, row.revision)
        seen_at = record.last_seen_at if record.last_seen_at is not None else now
        row.size = record.size
        row.etag = record.etag
        row.checksum_sha256 = record.checksum_sha256
        row.checksum_level = ChecksumLevel(record.checksum_level).value
        row.last_modified = to_ms(record.last_modified)
        row.last_seen_at = to_ms(seen_at)
        row.state = ObjectState(record.state).value
        row.drift = DriftState(record.drift).value
        self._session.flush()
        return object_from_row(row)

    @translate_errors
    def delete(
        self, profile_id: int, key: str, *, expected_revision: int
    ) -> None:
        row = _require(
            self._session, ObjectRow, (profile_id, key), what="object"
        )
        _expect(profile_id, expected_revision, row.revision)
        self._session.delete(row)
        self._session.flush()


class UploadRepositoryImpl:
    """``ports.catalog.UploadRepository`` (resumable sessions)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @translate_errors
    def find_resumable(
        self, profile_id: int, key: str, sha256: str
    ) -> UploadSession | None:
        row = self._session.scalars(
            select(UploadSessionRow)
            .where(
                UploadSessionRow.profile_id == profile_id,
                UploadSessionRow.key == key,
                UploadSessionRow.sha256 == sha256,
                UploadSessionRow.state.in_(ACTIVE_SESSION_STATES),
            )
            .order_by(UploadSessionRow.id.desc())
            .limit(1)
        ).first()
        return None if row is None else session_from_row(row)

    @translate_errors
    def get(self, session_id: int) -> UploadSession | None:
        row = self._session.get(UploadSessionRow, session_id)
        return None if row is None else session_from_row(row)

    @translate_errors
    def list_active(self, profile_id: int) -> Sequence[UploadSession]:
        rows = self._session.scalars(
            select(UploadSessionRow)
            .where(
                UploadSessionRow.profile_id == profile_id,
                UploadSessionRow.state.in_(ACTIVE_SESSION_STATES),
            )
            .order_by(UploadSessionRow.id)
        ).all()
        return [session_from_row(row) for row in rows]

    @translate_errors
    def insert(self, session: UploadSession, *, now: datetime) -> UploadSession:
        stamp = to_ms(now)
        row = UploadSessionRow(
            profile_id=session.profile_id,
            key=session.key,
            size=int(session.size),
            sha256=session.sha256,
            upload_id=session.upload_id,
            part_size=int(session.part_size),
            state=UploadSessionState(session.state).value,
            attempts=int(session.attempts),
            created_at=stamp,
            updated_at=stamp,
            revision=1,
        )
        self._session.add(row)
        self._session.flush()
        return session_from_row(row)

    @translate_errors
    def update(self, session: UploadSession, *, now: datetime) -> UploadSession:
        if session.id is None:
            raise StorageError("upload session has no id", code="STORE_NOT_FOUND")
        row = _require(
            self._session, UploadSessionRow, session.id, what="upload session"
        )
        _expect(session.id, session.revision, row.revision)
        row.profile_id = session.profile_id
        row.key = session.key
        row.size = int(session.size)
        row.sha256 = session.sha256
        row.upload_id = session.upload_id
        row.part_size = int(session.part_size)
        row.state = UploadSessionState(session.state).value
        row.attempts = int(session.attempts)
        row.updated_at = to_ms(now)
        self._session.flush()
        return session_from_row(row)

    @translate_errors
    def delete(self, session_id: int, *, expected_revision: int) -> None:
        row = _require(
            self._session, UploadSessionRow, session_id, what="upload session"
        )
        _expect(session_id, expected_revision, row.revision)
        self._session.delete(row)
        self._session.flush()


class UploadPartRepositoryImpl:
    """``ports.catalog.UploadPartRepository`` (composite key, append + update)."""

    def __init__(self, session: Session) -> None:
        self._session = session

    @translate_errors
    def list(self, session_id: int) -> Sequence[UploadPart]:
        rows = self._session.scalars(
            select(UploadPartRow)
            .where(UploadPartRow.session_id == session_id)
            .order_by(UploadPartRow.part_number)
        ).all()
        return [part_from_row(row) for row in rows]

    @translate_errors
    def insert_many(
        self, parts: Sequence[UploadPart], *, now: datetime
    ) -> Sequence[UploadPart]:
        rows: list[UploadPartRow] = []
        for part in parts:
            stamp = to_ms(part.updated_at if part.updated_at is not None else now)
            row = UploadPartRow(
                session_id=part.session_id,
                part_number=int(part.part_number),
                etag=part.etag,
                checksum_sha256=part.checksum_sha256,
                size=int(part.size),
                state=UploadPartState(part.state).value,
                updated_at=stamp,
                revision=1,
            )
            self._session.add(row)
            rows.append(row)
        self._session.flush()
        return [part_from_row(row) for row in rows]

    @translate_errors
    def update(self, part: UploadPart, *, now: datetime) -> UploadPart:
        row = _require(
            self._session,
            UploadPartRow,
            (part.session_id, part.part_number),
            what="upload part",
        )
        _expect(part.session_id, part.revision, row.revision)
        row.etag = part.etag
        row.checksum_sha256 = part.checksum_sha256
        row.size = int(part.size)
        row.state = UploadPartState(part.state).value
        row.updated_at = to_ms(now)
        self._session.flush()
        return part_from_row(row)

    @translate_errors
    def delete(
        self, session_id: int, part_number: int, *, expected_revision: int
    ) -> None:
        row = _require(
            self._session,
            UploadPartRow,
            (session_id, part_number),
            what="upload part",
        )
        _expect(session_id, expected_revision, row.revision)
        self._session.delete(row)
        self._session.flush()


class SqliteCatalogSession:
    """A ``ports.catalog.CatalogSession``: six repositories over one ORM session."""

    __slots__ = (
        "profiles",
        "capabilities",
        "entries",
        "objects",
        "uploads",
        "upload_parts",
    )

    def __init__(self, session: Session) -> None:
        self.profiles = ProfileRepositoryImpl(session)
        self.capabilities = CapabilityRepositoryImpl(session)
        self.entries = EntryRepositoryImpl(session)
        self.objects = ObjectRepositoryImpl(session)
        self.uploads = UploadRepositoryImpl(session)
        self.upload_parts = UploadPartRepositoryImpl(session)


def build_session(session: Session) -> SqliteCatalogSession:
    """Build the six-repository session for an ORM ``Session``."""
    return SqliteCatalogSession(session)


__all__ = [
    "CapabilityRepositoryImpl",
    "EntryRepositoryImpl",
    "ObjectRepositoryImpl",
    "ProfileRepositoryImpl",
    "SqliteCatalogSession",
    "UploadPartRepositoryImpl",
    "UploadRepositoryImpl",
    "build_session",
    "from_ms",
    "to_ms",
    "to_storage_error",
    "translate_errors",
]
