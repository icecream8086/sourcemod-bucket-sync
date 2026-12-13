"""Bucket-profile use cases (DOMAIN-MODEL sections 2 and 5.5).

``CatalogService`` is the only application entry point that touches
``profiles``: it validates the bucket identity (:func:`validate_profile_identity`),
keeps the natural key unique, owns ``config.toml [workspace] active_profile_id``
and publishes ``ProfileChanged`` **after** the configuration write.

The bookkeeping rules implemented here come from DOMAIN-MODEL section 2:

* ``name`` is display-only (1-64 chars after ``strip``; duplicates legal);
* ``endpoint`` is ``http(s)://``, has no trailing ``/`` and no userinfo;
* ``region`` is non-empty (v1 tightening, no empty-region default);
* ``bucket`` is non-empty and contains no ``/`` and is not a URL;
* ``(endpoint, bucket, region, path_style)`` is the natural key of "the same
  bucket", so creating/updating onto an occupied identity is a
  ``PROFILE_IDENTITY_CONFLICT`` instead of a second row.

Concurrency follows ``ports/catalog.py`` v2: every mutation reads the entity
(or takes the revision the caller read), mutates it, and writes with that
revision; the adapter performs the compare inside the transaction and raises
``RevisionConflict``.  Nothing here invents or forces a revision.

Pure Python only: no Qt, no sqlite3, no boto3, no ``os``/``pathlib``, no
``tomllib``/``tomlkit`` (ARCHITECTURE section 3).  Time comes from the injected
:class:`~bucket_publisher.ports.clock.Clock`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Mapping, Sequence

from ..domain.errors import ConflictError, StorageError, ValidationFailure
from ..domain.events import ProfileChanged
from ..domain.models import (
    BucketProfile,
    EntryStatus,
    MapEntry,
    ProfileCapability,
    Severity,
    ValidationIssue,
)
from ..domain.validation import make_issue
from ..ports.catalog import CatalogSession, CatalogStore
from ..ports.clock import Clock
from ..ports.events import EventBus
from ..ports.settings import ConfigStore

logger = logging.getLogger(__name__)

PROFILE_NAME_MAX = 64

# Stable UPPER_SNAKE codes for the four identity fields.  DOMAIN-MODEL section
# 4.7 has no ``PROFILE_*`` row (it only covers entries/import/export), so these
# four codes are the application-level extension; ``make_issue`` derives
# ``validation.profile_*`` message keys for them.
PROFILE_NAME_INVALID = "PROFILE_NAME_INVALID"
PROFILE_ENDPOINT_INVALID = "PROFILE_ENDPOINT_INVALID"
PROFILE_BUCKET_INVALID = "PROFILE_BUCKET_INVALID"
PROFILE_REGION_INVALID = "PROFILE_REGION_INVALID"
PROFILE_PATH_STYLE_INVALID = "PROFILE_PATH_STYLE_INVALID"
PROFILE_IDENTITY_CONFLICT = "PROFILE_IDENTITY_CONFLICT"
STORE_NOT_FOUND = "STORE_NOT_FOUND"

_ENDPOINT_SCHEMES = ("http://", "https://")


# --------------------------------------------------------------------------- #
# identity validation (pure)
# --------------------------------------------------------------------------- #
def _profile_issue(
    code: str, field: str, params: Mapping[str, str | int] | None = None
) -> ValidationIssue:
    return make_issue(code, field=field, params=params)


def _has_control(text: str) -> bool:
    return any(ord(char) <= 0x1F or ord(char) == 0x7F for char in text)


def validate_name(name: str) -> tuple[ValidationIssue, ...]:
    """``name`` is 1-64 characters after trimming; duplicates are legal."""
    if not isinstance(name, str):
        return (_profile_issue(PROFILE_NAME_INVALID, "name", {"reason": "type"}),)
    stripped = name.strip()
    if stripped == "":
        return (_profile_issue(PROFILE_NAME_INVALID, "name", {"reason": "empty"}),)
    if len(stripped) > PROFILE_NAME_MAX:
        return (
            _profile_issue(
                PROFILE_NAME_INVALID,
                "name",
                {"reason": "too_long", "length": len(stripped), "limit": PROFILE_NAME_MAX},
            ),
        )
    if _has_control(name):
        return (_profile_issue(PROFILE_NAME_INVALID, "name", {"reason": "control"}),)
    return ()


def validate_endpoint(endpoint: str) -> tuple[ValidationIssue, ...]:
    """``http(s)://host[:port][/path]`` -- no trailing ``/``, no userinfo."""
    if not isinstance(endpoint, str):
        return (
            _profile_issue(PROFILE_ENDPOINT_INVALID, "endpoint", {"reason": "type"}),
        )
    if endpoint.strip() == "":
        return (
            _profile_issue(PROFILE_ENDPOINT_INVALID, "endpoint", {"reason": "empty"}),
        )
    if endpoint != endpoint.strip() or any(char.isspace() for char in endpoint):
        return (
            _profile_issue(
                PROFILE_ENDPOINT_INVALID, "endpoint", {"reason": "whitespace"}
            ),
        )
    if _has_control(endpoint):
        return (
            _profile_issue(PROFILE_ENDPOINT_INVALID, "endpoint", {"reason": "control"}),
        )
    lowered = endpoint.lower()
    scheme = next(
        (candidate for candidate in _ENDPOINT_SCHEMES if lowered.startswith(candidate)),
        None,
    )
    if scheme is None:
        return (
            _profile_issue(PROFILE_ENDPOINT_INVALID, "endpoint", {"reason": "scheme"}),
        )
    rest = endpoint[len(scheme) :]
    if rest == "" or rest.startswith("/"):
        return (
            _profile_issue(PROFILE_ENDPOINT_INVALID, "endpoint", {"reason": "host"}),
        )
    if rest.endswith("/"):
        return (
            _profile_issue(
                PROFILE_ENDPOINT_INVALID, "endpoint", {"reason": "trailing_slash"}
            ),
        )
    if "?" in endpoint or "#" in endpoint:
        return (
            _profile_issue(
                PROFILE_ENDPOINT_INVALID, "endpoint", {"reason": "query_or_fragment"}
            ),
        )
    authority = rest.split("/", 1)[0]
    if authority == "":
        return (
            _profile_issue(PROFILE_ENDPOINT_INVALID, "endpoint", {"reason": "host"}),
        )
    if "@" in authority:
        return (
            _profile_issue(PROFILE_ENDPOINT_INVALID, "endpoint", {"reason": "userinfo"}),
        )
    return ()


def validate_bucket(bucket: str) -> tuple[ValidationIssue, ...]:
    """Non-empty, no ``/``, not a URL."""
    if not isinstance(bucket, str):
        return (
            _profile_issue(PROFILE_BUCKET_INVALID, "bucket", {"reason": "type"}),
        )
    if bucket.strip() == "" or bucket != bucket.strip():
        return (
            _profile_issue(PROFILE_BUCKET_INVALID, "bucket", {"reason": "empty"}),
        )
    if "/" in bucket or "\\" in bucket or "://" in bucket:
        return (
            _profile_issue(PROFILE_BUCKET_INVALID, "bucket", {"reason": "slash"}),
        )
    if any(char.isspace() for char in bucket) or _has_control(bucket):
        return (
            _profile_issue(
                PROFILE_BUCKET_INVALID, "bucket", {"reason": "whitespace"}
            ),
        )
    return ()


def validate_region(region: str) -> tuple[ValidationIssue, ...]:
    """v1: ``region`` must be non-empty (DOMAIN-MODEL section 2)."""
    if not isinstance(region, str):
        return (
            _profile_issue(PROFILE_REGION_INVALID, "region", {"reason": "type"}),
        )
    if region.strip() == "" or region != region.strip():
        return (
            _profile_issue(PROFILE_REGION_INVALID, "region", {"reason": "empty"}),
        )
    if any(char.isspace() for char in region) or _has_control(region):
        return (
            _profile_issue(PROFILE_REGION_INVALID, "region", {"reason": "whitespace"}),
        )
    return ()


def validate_profile_identity(
    name: str,
    endpoint: str,
    bucket: str,
    region: str,
    *,
    path_style: bool = True,
) -> tuple[ValidationIssue, ...]:
    """All profile-identity findings, in stable field order."""
    issues: list[ValidationIssue] = []
    issues.extend(validate_name(name))
    issues.extend(validate_endpoint(endpoint))
    issues.extend(validate_bucket(bucket))
    issues.extend(validate_region(region))
    if type(path_style) is not bool:
        issues.append(
            _profile_issue(
                PROFILE_PATH_STYLE_INVALID, "path_style", {"reason": "type"}
            )
        )
    return tuple(issues)


def _errors(issues: Sequence[ValidationIssue]) -> tuple[ValidationIssue, ...]:
    return tuple(issue for issue in issues if issue.severity is Severity.ERROR)


def require_profile_row(
    session: CatalogSession, profile_id: int
) -> BucketProfile:
    """Fetch a profile inside an open session; raise ``STORE_NOT_FOUND``."""
    profile = session.profiles.get(int(profile_id))
    if profile is None:
        raise StorageError(
            f"profile {profile_id} does not exist", code=STORE_NOT_FOUND
        )
    return profile


# --------------------------------------------------------------------------- #
# read models
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ProfileStats:
    """Per-status entry counts for one profile (zero-filled, all four statuses)."""

    profile_id: int
    counts: Mapping[EntryStatus, int]

    def count(self, status: EntryStatus) -> int:
        return int(self.counts.get(EntryStatus(status), 0))

    @property
    def draft(self) -> int:
        return self.count(EntryStatus.DRAFT)

    @property
    def uploaded(self) -> int:
        return self.count(EntryStatus.UPLOADED)

    @property
    def failed(self) -> int:
        return self.count(EntryStatus.FAILED)

    @property
    def disabled(self) -> int:
        return self.count(EntryStatus.DISABLED)

    @property
    def total(self) -> int:
        return sum(int(value) for value in self.counts.values())


@dataclass(frozen=True, slots=True)
class ObjectSummary:
    """Read-only projection of the ``objects`` cache for one profile.

    ``count`` is the number of cached remote objects; ``last_seen_at`` is the
    newest ``objects.last_seen_at`` (``None`` when the cache is empty).  This is
    a local reading only: nothing here lists or heads a real bucket.
    """

    profile_id: int
    count: int
    last_seen_at: datetime | None = None


# --------------------------------------------------------------------------- #
# use cases
# --------------------------------------------------------------------------- #
class CatalogService:
    """Bucket-profile CRUD, active-profile resolution and entry stats."""

    def __init__(
        self,
        catalog: CatalogStore,
        config: ConfigStore,
        events: EventBus,
        clock: Clock,
    ) -> None:
        self._catalog = catalog
        self._config = config
        self._events = events
        self._clock = clock

    # -- queries -------------------------------------------------------
    def list_profiles(self) -> tuple[BucketProfile, ...]:
        with self._catalog.read() as session:
            return tuple(session.profiles.list())

    def get_profile(self, profile_id: int) -> BucketProfile | None:
        with self._catalog.read() as session:
            return session.profiles.get(int(profile_id))

    def require_profile(self, profile_id: int) -> BucketProfile:
        with self._catalog.read() as session:
            return require_profile_row(session, int(profile_id))

    def active_profile_id(self) -> int | None:
        """The authority is ``config.toml [workspace] active_profile_id``."""
        return self._config.load().active_profile_id

    def active_profile(self) -> BucketProfile | None:
        """Resolved active profile, or ``None`` when unset/dangling."""
        profile_id = self.active_profile_id()
        if profile_id is None:
            return None
        return self.get_profile(int(profile_id))

    def stats(self, profile_id: int) -> ProfileStats:
        """Entry counts by status for ``profile_id`` (zero-filled)."""
        with self._catalog.read() as session:
            counts = dict(session.entries.counts(int(profile_id)))
        return ProfileStats(profile_id=int(profile_id), counts=counts)

    def capability(self, profile_id: int) -> ProfileCapability | None:
        """Last persisted probe snapshot for ``profile_id`` (never probes).

        ``None`` means "never probed" (DOMAIN-MODEL section 7); a row may be
        older than the ``[probe] cache_success`` TTL, which the caller shows as
        stale instead of hiding.
        """
        with self._catalog.read() as session:
            return session.capabilities.get(int(profile_id))

    def object_summary(self, profile_id: int) -> ObjectSummary:
        """Cached-remote-object count + newest ``last_seen_at`` (local read)."""
        with self._catalog.read() as session:
            records = tuple(session.objects.list(int(profile_id)))
        last_seen: datetime | None = None
        for record in records:
            stamp = record.last_seen_at
            if stamp is not None and (last_seen is None or stamp > last_seen):
                last_seen = stamp
        return ObjectSummary(
            profile_id=int(profile_id),
            count=len(records),
            last_seen_at=last_seen,
        )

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
        """Compatibility delegate: UI-LAYER names ``CatalogService.list_entries``.

        The owning use case is :meth:`EntryService.list_entries`; this wrapper
        keeps the controller contract in UI-LAYER section 4 working without a
        second code path.
        """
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

    # -- commands ------------------------------------------------------
    def create_profile(
        self,
        name: str,
        endpoint: str,
        bucket: str,
        region: str,
        *,
        path_style: bool = True,
    ) -> BucketProfile:
        """Insert one profile; duplicate natural key is a conflict, not a row."""
        issues = validate_profile_identity(
            name, endpoint, bucket, region, path_style=path_style
        )
        errors = _errors(issues)
        if errors:
            raise ValidationFailure(issues)
        now = self._clock.now()
        candidate = BucketProfile(
            name=name.strip(),
            endpoint=endpoint,
            region=region,
            bucket=bucket,
            path_style=bool(path_style),
        )

        def write(session: CatalogSession) -> BucketProfile:
            existing = session.profiles.find_identity(
                candidate.endpoint,
                candidate.bucket,
                candidate.region,
                candidate.path_style,
            )
            if existing is not None:
                raise ConflictError(
                    f"profile identity already exists (id={existing.id})",
                    code=PROFILE_IDENTITY_CONFLICT,
                    entry_ids=(int(existing.id),) if existing.id is not None else (),
                )
            return session.profiles.insert(candidate, now=now)

        created = self._catalog.write(write)
        logger.info(
            "profile.created id=%s endpoint=%s bucket=%s region=%s",
            created.id,
            created.endpoint,
            created.bucket,
            created.region,
        )
        return created

    def update_profile(
        self,
        profile_id: int,
        *,
        name: str | None = None,
        endpoint: str | None = None,
        bucket: str | None = None,
        region: str | None = None,
        path_style: bool | None = None,
    ) -> BucketProfile:
        """Update name/identity fields; renaming onto another profile conflicts."""
        current = self.require_profile(profile_id)
        merged = replace(
            current,
            name=current.name if name is None else name,
            endpoint=current.endpoint if endpoint is None else endpoint,
            bucket=current.bucket if bucket is None else bucket,
            region=current.region if region is None else region,
            path_style=current.path_style if path_style is None else path_style,
        )
        issues = validate_profile_identity(
            merged.name,
            merged.endpoint,
            merged.bucket,
            merged.region,
            path_style=merged.path_style,
        )
        errors = _errors(issues)
        if errors:
            raise ValidationFailure(issues)
        merged = replace(merged, name=merged.name.strip())
        identity_changed = (
            merged.endpoint != current.endpoint
            or merged.bucket != current.bucket
            or merged.region != current.region
            or merged.path_style != current.path_style
        )
        now = self._clock.now()

        def write(session: CatalogSession) -> BucketProfile:
            require_profile_row(session, profile_id)
            if identity_changed:
                clash = session.profiles.find_identity(
                    merged.endpoint,
                    merged.bucket,
                    merged.region,
                    merged.path_style,
                )
                if clash is not None and clash.id != merged.id:
                    raise ConflictError(
                        f"profile identity already exists (id={clash.id})",
                        code=PROFILE_IDENTITY_CONFLICT,
                        entry_ids=(int(clash.id),) if clash.id is not None else (),
                    )
            return session.profiles.update(merged, now=now)

        updated = self._catalog.write(write)
        logger.info(
            "profile.updated id=%s identity_changed=%s", updated.id, identity_changed
        )
        if identity_changed:
            # The connection target of the active profile changed; refresh
            # controllers the same way a switch does.
            self._events.publish(ProfileChanged(profile_id=updated.id))
        return updated

    def delete_profile(self, profile_id: int) -> None:
        """Delete one profile; the FK cascade removes entries/sessions/objects."""
        profile = self.require_profile(profile_id)
        active = self.active_profile_id()

        def write(session: CatalogSession) -> None:
            # Read-then-delete inside one transaction: the expected revision is
            # the one we just read, never a client-supplied guess.
            row = require_profile_row(session, profile_id)
            session.profiles.delete(int(profile_id), expected_revision=row.revision)

        self._catalog.write(write)
        logger.info("profile.deleted id=%s", profile.id)
        if active is not None and int(active) == int(profile_id):
            # The active pointer lives in config.toml, not in the database, so
            # clearing it is a separate (idempotent) write.
            self._config.set_active_profile(None)
            self._events.publish(ProfileChanged(profile_id=None))

    def set_active_profile(self, profile_id: int | None) -> None:
        """Write ``active_profile_id`` then publish ``ProfileChanged``."""
        if profile_id is not None:
            self.require_profile(int(profile_id))
        self._config.set_active_profile(
            None if profile_id is None else int(profile_id)
        )
        logger.info("profile.active id=%s", profile_id)
        self._events.publish(ProfileChanged(profile_id=profile_id))


__all__ = [
    "PROFILE_BUCKET_INVALID",
    "PROFILE_ENDPOINT_INVALID",
    "PROFILE_IDENTITY_CONFLICT",
    "PROFILE_NAME_INVALID",
    "PROFILE_NAME_MAX",
    "PROFILE_PATH_STYLE_INVALID",
    "PROFILE_REGION_INVALID",
    "STORE_NOT_FOUND",
    "CatalogService",
    "ObjectSummary",
    "ProfileStats",
    "require_profile_row",
    "validate_bucket",
    "validate_endpoint",
    "validate_name",
    "validate_profile_identity",
    "validate_region",
]
