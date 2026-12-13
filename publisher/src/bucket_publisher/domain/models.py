"""Domain entities and value objects.

Pure Python only: no PySide6, no boto3, no sqlite3, no os/pathlib
(see ARCHITECTURE section 3 and tests/test_layering.py).

Field names follow DOMAIN-MODEL section 2. Entities carry ``datetime`` (UTC) in
the domain; adapters are the only place that converts to epoch milliseconds.
Unpersisted entities carry ``id is None``; repositories assign ids.

Forbidden columns (never added back): settings key/value, plugin state, log or
event rows, JSON blobs, credentials, last_error. Failure reasons travel through
events and the log file, never through the catalog.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Mapping


class EntryStatus(StrEnum):
    """Whether an entry may enter the exported ``sync_map.toml``.

    ``draft`` -> ``uploaded`` / ``failed`` / ``disabled`` (DOMAIN-MODEL section 3).
    Transport progress is *not* an entry status; it belongs to the upload job.
    """

    DRAFT = "draft"
    UPLOADED = "uploaded"
    FAILED = "failed"
    DISABLED = "disabled"


class EntryOrigin(StrEnum):
    """Where an entry came from (DOMAIN-MODEL section 2)."""

    MANUAL = "manual"
    IMPORT = "import"


class ChecksumLevel(StrEnum):
    """ADR-009: how a stored checksum was produced."""

    NONE = "none"
    FULL_OBJECT = "full_object"
    COMPOSITE = "composite"
    LOCAL_ONLY = "local_only"


class ObjectState(StrEnum):
    """Upload state recorded in the object directory."""

    UNKNOWN = "unknown"
    PENDING = "pending"
    UPLOADED = "uploaded"
    FAILED = "failed"
    CORRUPT = "corrupt"


class DriftState(StrEnum):
    """Remote-drift marker, written only by an explicit refresh."""

    UNKNOWN = "unknown"
    CLEAN = "clean"
    REMOTE_MISSING = "remote-missing"
    REMOTE_DRIFT = "remote-drift"


class Severity(StrEnum):
    """Severity of a validation issue (DOMAIN-MODEL section 2)."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class UploadSessionState(StrEnum):
    """``upload_sessions.state`` (UPLOAD-PIPELINE section 4)."""

    PENDING = "pending"
    UPLOADING = "uploading"
    COMPLETING = "completing"
    COMPLETED = "completed"
    ABORTED = "aborted"
    EXPIRED = "expired"


class UploadPartState(StrEnum):
    """``upload_parts.state``."""

    PLANNED = "planned"
    UPLOADING = "uploading"
    UPLOADED = "uploaded"
    FAILED = "failed"
    UNKNOWN = "unknown"


class PlanAction(StrEnum):
    """What a publish plan wants to do with one ``(profile, key)`` group."""

    UPLOAD = "upload"
    SKIP_CACHED = "skip_cached"
    SKIP_DISABLED = "skip_disabled"
    EXCLUDED = "excluded"


class DegradedCode(StrEnum):
    """Stable capability-degradation codes (``profile_capability_degraded.code``).

    UPPER_SNAKE on purpose: the column is a constrained code, not free text.
    ``probe_*`` codes are produced by the probe, ``checksum_*`` by a real upload
    that discovered a missing server-side checksum feature.
    """

    CHECKSUM_MULTIPART_UNSUPPORTED = "CHECKSUM_MULTIPART_UNSUPPORTED"
    CHECKSUM_SINGLE_PUT_UNSUPPORTED = "CHECKSUM_SINGLE_PUT_UNSUPPORTED"
    PROBE_UNAVAILABLE = "PROBE_UNAVAILABLE"
    PROBE_PARTIAL = "PROBE_PARTIAL"
    PROBE_LIST_PARTS_MISSING = "PROBE_LIST_PARTS_MISSING"


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    """A single, translatable validation finding.

    Carries ``code`` + ``params`` only, never a translated sentence.
    """

    code: str
    severity: Severity = Severity.ERROR
    field: str | None = None
    message_key: str = ""
    params: Mapping[str, str | int] = dataclasses.field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BucketProfile:
    """One S3-compatible bucket identity. Never contains credentials.

    ``(endpoint, bucket, region, path_style)`` is the natural key of "the same
    bucket"; ``name`` is display-only and may repeat.
    """

    name: str
    endpoint: str
    region: str
    bucket: str
    path_style: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None
    revision: int = 1
    id: int | None = None


@dataclass(frozen=True, slots=True)
class ProfileCapability:
    """The last probe snapshot for one profile (1:1 with ``profiles``).

    ``degraded_codes`` projects the ``profile_capability_degraded`` child rows;
    storing the tuple is a read model only, never a JSON column.
    """

    profile_id: int
    probed_at: datetime
    s3_standard: bool
    sha256_single_put: bool
    sha256_multipart_part: bool
    multipart: bool
    probe_version: int = 0
    degraded_codes: tuple[str, ...] = ()
    revision: int = 1


@dataclass(frozen=True, slots=True)
class MapEntry:
    """A row of the sync map ("key / dest / sync / sha256" ledger).

    ``dest`` keeps the user's raw text (only trimmed); the effective dest is a
    derived value and is never stored (DOMAIN-MODEL section 2).
    """

    profile_id: int
    key: str
    dest: str | None = None
    sync: bool = True
    sha256: str | None = None
    local_path: str | None = None
    size: int | None = None
    origin: EntryOrigin = EntryOrigin.MANUAL
    status: EntryStatus = EntryStatus.DRAFT
    revision: int = 1
    needs_reexport: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None
    id: int | None = None


@dataclass(frozen=True, slots=True)
class ObjectRecord:
    """Known remote object, keyed by ``(profile_id, key)``.

    ``etag`` is opaque and is never treated as a SHA-256 (ADR-009).
    """

    profile_id: int
    key: str
    size: int | None = None
    etag: str | None = None
    checksum_sha256: str | None = None
    checksum_level: ChecksumLevel = ChecksumLevel.NONE
    last_modified: datetime | None = None
    last_seen_at: datetime | None = None
    state: ObjectState = ObjectState.UNKNOWN
    drift: DriftState = DriftState.UNKNOWN
    revision: int = 1


@dataclass(frozen=True, slots=True)
class UploadSession:
    """A resumable multipart session (``upload_sessions``)."""

    profile_id: int
    key: str
    size: int
    sha256: str
    upload_id: str
    part_size: int = 50331648
    state: UploadSessionState = UploadSessionState.PENDING
    attempts: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
    revision: int = 1
    id: int | None = None


@dataclass(frozen=True, slots=True)
class UploadPart:
    """One part of a multipart session (``upload_parts``)."""

    session_id: int
    part_number: int
    size: int
    etag: str = ""
    checksum_sha256: str | None = None
    state: UploadPartState = UploadPartState.PLANNED
    updated_at: datetime | None = None
    revision: int = 1


@dataclass(frozen=True, slots=True)
class PlanItem:
    """One planned action; several entries may share one ``key``/upload."""

    entry_id: int
    entry_ids: tuple[int, ...]
    key: str
    dest: str
    action: PlanAction
    size: int | None = None
    sha256: str | None = None
    parts: int = 0
    class_a_estimate: int = 0
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PublishPlan:
    """Deterministic snapshot of "what a publish would do" (DOMAIN-MODEL section 2)."""

    profile_id: int
    items: tuple[PlanItem, ...] = ()
    totals: Mapping[str, int] = field(default_factory=dict)
    issues: tuple[ValidationIssue, ...] = ()
    blocking: bool = True
