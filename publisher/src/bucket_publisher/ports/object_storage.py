"""``ObjectStorage`` port: the only upload surface the application knows.

The signatures in this module are the single source of truth (UPLOAD-PIPELINE
section 1, R-02). PLUGIN-CONTRACT's ``storage_backend`` extension point must
match them verbatim; ``tests/test_storage_contract.py`` snapshots them.

Only the adapter may import boto3/botocore. Port exceptions below are what the
application catches; botocore types never leak past the adapter.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO, NamedTuple, NewType, Protocol, Sequence

from ..domain.models import ChecksumLevel, DegradedCode

Sha256 = NewType("Sha256", str)
ObjectKey = NewType("ObjectKey", str)


class ByteSource(Protocol):
    """Re-openable byte range source; ``open`` must return a *fresh* handle.

    A retry calls ``open`` again, so passing an already-consumed stream fails
    by construction (UPLOAD-PIPELINE section 1).
    """

    size: int

    def open(self, offset: int, length: int) -> BinaryIO: ...


class RemoteObjectMeta(NamedTuple):
    """Port DTO for one remote object (no profile_id / last_seen_at)."""

    key: ObjectKey
    size: int
    etag: str | None
    sha256: Sha256 | None
    checksum_level: ChecksumLevel
    content_type: str | None
    last_modified: datetime | None


class RemotePart(NamedTuple):
    """Port DTO for one uploaded part; same meaning as an ``upload_parts`` row."""

    part_number: int
    etag: str | None
    checksum_sha256: Sha256 | None
    size: int


class PartPage(NamedTuple):
    """One ``ListParts`` page (max 1000 entries)."""

    parts: tuple[RemotePart, ...]
    is_truncated: bool
    next_marker: str | None


@dataclass(frozen=True, slots=True)
class StorageCapabilities:
    """Result of a capability probe; persisted as one row plus degraded rows."""

    s3_standard: bool
    sha256_single_put: bool
    sha256_multipart_part: bool
    multipart: bool
    degraded: tuple[DegradedCode, ...] = ()
    probe_version: int = 1
    probed_at: datetime | None = None


class ObjectStorage(Protocol):
    """S3-compatible object store.

    ``head_or_none`` always performs a remote HeadObject (Class B); it never
    consults the local catalog. Deciding whether a network call is needed is
    the application's job.
    """

    def probe(self) -> StorageCapabilities: ...

    def head_or_none(self, key: ObjectKey) -> RemoteObjectMeta | None: ...

    def list(
        self,
        prefix: str = "",
        after: str | None = None,
        limit: int = 1000,
    ) -> list[RemoteObjectMeta]: ...

    def put_object(
        self,
        key: ObjectKey,
        src: ByteSource,
        *,
        length: int,
        sha256: Sha256 | None,
        content_type: str,
    ) -> RemoteObjectMeta: ...

    def create_multipart(
        self,
        key: ObjectKey,
        *,
        content_type: str,
        checksum: bool,
    ) -> str: ...

    def upload_part(
        self,
        key: ObjectKey,
        upload_id: str,
        part_number: int,
        src: ByteSource,
        *,
        length: int,
        sha256: Sha256 | None,
    ) -> RemotePart: ...

    def list_parts(
        self,
        key: ObjectKey,
        upload_id: str,
        marker: str | None = None,
    ) -> PartPage: ...

    def complete(
        self,
        key: ObjectKey,
        upload_id: str,
        parts: Sequence[RemotePart],
    ) -> RemoteObjectMeta: ...

    def abort(self, key: ObjectKey, upload_id: str) -> None: ...


class StorageError(Exception):
    """Base class for every port-level storage failure (retryable=false by default)."""

    code = "STORAGE_ERROR"
    retryable = False

    def __init__(self, message: str = "", *, detail: str | None = None) -> None:
        super().__init__(message or self.code)
        self.detail = detail


class StorageUnavailable(StorageError):
    code = "STORAGE_UNAVAILABLE"
    retryable = True


class RateLimited(StorageError):
    code = "STORAGE_RATE_LIMITED"
    retryable = True

    def __init__(self, message: str = "", *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class AuthError(StorageError):
    code = "STORAGE_AUTH"


class BucketNotFound(StorageError):
    code = "STORAGE_BUCKET_NOT_FOUND"


class ObjectNotFound(StorageError):
    code = "STORAGE_OBJECT_NOT_FOUND"


class NoSuchUpload(StorageError):
    code = "STORAGE_NO_SUCH_UPLOAD"


class InvalidPart(StorageError):
    code = "STORAGE_INVALID_PART"


class InvalidPartOrder(StorageError):
    code = "STORAGE_INVALID_PART_ORDER"


class ChecksumMismatch(StorageError):
    code = "STORAGE_CHECKSUM_MISMATCH"
    retryable = True


class TooManyParts(StorageError):
    code = "STORAGE_TOO_MANY_PARTS"


class EntityTooLarge(StorageError):
    code = "STORAGE_ENTITY_TOO_LARGE"


class UnsupportedCapability(StorageError):
    code = "STORAGE_UNSUPPORTED_CAPABILITY"
