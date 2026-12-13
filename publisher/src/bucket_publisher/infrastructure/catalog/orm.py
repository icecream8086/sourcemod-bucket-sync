"""SQLAlchemy 2.0 ORM mappings for the eight workspace tables.

This module is the *only* description of the physical schema.  Table creation,
column/constraint inspection and migrations all go through this metadata; no
hand-written ``CREATE TABLE`` / data SQL exists anywhere in the package.

Optimistic locking: every mutable entity carries ``revision`` and maps it with
``version_id_col``, so the ORM itself adds ``WHERE revision = :loaded`` to
``UPDATE``/``DELETE`` statements.  Repositories compare the caller's expected
revision first to raise a meaningful :class:`RevisionConflict`.

Naming follows DOMAIN-MODEL section 6.2 (the v1 DDL), with the user-mandated
``revision`` column added to ``profiles``, ``profile_capabilities``, ``objects``,
``upload_sessions`` and ``upload_parts`` (``entries`` already had one).
"""

from __future__ import annotations

from hashlib import sha256

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects import sqlite as sqlite_dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import CreateIndex, CreateTable

#: ``upload_sessions.state`` values that participate in the partial unique index.
ACTIVE_SESSION_STATES: tuple[str, ...] = ("pending", "uploading", "completing")


class Base(DeclarativeBase):
    """Declarative base for every workspace table."""


class ProfileRow(Base):
    """``profiles``: one S3-compatible bucket identity."""

    __tablename__ = "profiles"
    __table_args__ = (
        UniqueConstraint(
            "endpoint", "bucket", "region", "path_style", name="ux_profiles_identity"
        ),
        CheckConstraint(
            "length(trim(name)) BETWEEN 1 AND 64", name="ck_profiles_name_length"
        ),
        CheckConstraint(
            "length(trim(endpoint)) >= 1", name="ck_profiles_endpoint"
        ),
        CheckConstraint("length(trim(region)) >= 1", name="ck_profiles_region"),
        CheckConstraint(
            "length(trim(bucket)) >= 1 AND bucket NOT LIKE '%/%'",
            name="ck_profiles_bucket",
        ),
        CheckConstraint("path_style IN (0, 1)", name="ck_profiles_path_style"),
        CheckConstraint("revision >= 1", name="ck_profiles_revision"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    region: Mapped[str] = mapped_column(Text, nullable=False)
    bucket: Mapped[str] = mapped_column(Text, nullable=False)
    path_style: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    created_at: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )

    __mapper_args__ = {"version_id_col": revision}


class ProfileCapabilityRow(Base):
    """``profile_capabilities``: the last probe snapshot (1:1 with profiles)."""

    __tablename__ = "profile_capabilities"
    __table_args__ = (
        CheckConstraint("probe_version >= 0", name="ck_capabilities_probe_version"),
        CheckConstraint("s3_standard IN (0, 1)", name="ck_capabilities_s3_standard"),
        CheckConstraint(
            "sha256_single_put IN (0, 1)", name="ck_capabilities_sha256_single"
        ),
        CheckConstraint(
            "sha256_multipart_part IN (0, 1)",
            name="ck_capabilities_sha256_multipart",
        ),
        CheckConstraint("multipart IN (0, 1)", name="ck_capabilities_multipart"),
        CheckConstraint("revision >= 1", name="ck_capabilities_revision"),
    )

    profile_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("profiles.id", ondelete="CASCADE"),
        primary_key=True,
    )
    probe_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    probed_at: Mapped[int] = mapped_column(Integer, nullable=False)
    s3_standard: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256_single_put: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256_multipart_part: Mapped[int] = mapped_column(Integer, nullable=False)
    multipart: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )

    __mapper_args__ = {"version_id_col": revision}


class ProfileCapabilityDegradedRow(Base):
    """``profile_capability_degraded``: stable UPPER_SNAKE degradation codes."""

    __tablename__ = "profile_capability_degraded"
    __table_args__ = (
        CheckConstraint("code <> ''", name="ck_degraded_code"),
        {"sqlite_with_rowid": False},
    )

    profile_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("profiles.id", ondelete="CASCADE"),
        primary_key=True,
    )
    code: Mapped[str] = mapped_column(Text, primary_key=True)


class EntryRow(Base):
    """``entries``: one row of the key/dest/sync/sha256 ledger."""

    __tablename__ = "entries"
    __table_args__ = (
        CheckConstraint("key <> ''", name="ck_entries_key"),
        CheckConstraint(
            "dest IS NULL OR dest <> ''", name="ck_entries_dest"
        ),
        CheckConstraint("sync IN (0, 1)", name="ck_entries_sync"),
        CheckConstraint(
            "sha256 IS NULL OR (length(sha256) = 64"
            " AND sha256 NOT GLOB '*[^0-9a-f]*')",
            name="ck_entries_sha256",
        ),
        CheckConstraint(
            "local_path IS NULL OR local_path <> ''", name="ck_entries_local_path"
        ),
        CheckConstraint("size IS NULL OR size >= 0", name="ck_entries_size"),
        CheckConstraint("origin IN ('manual', 'import')", name="ck_entries_origin"),
        CheckConstraint(
            "status IN ('draft', 'uploaded', 'failed', 'disabled')",
            name="ck_entries_status",
        ),
        CheckConstraint("revision >= 1", name="ck_entries_revision"),
        CheckConstraint("needs_reexport IN (0, 1)", name="ck_entries_needs_reexport"),
        CheckConstraint("key NOT LIKE '%://%'", name="ck_entries_key_no_url"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(Text, nullable=False)
    dest: Mapped[str | None] = mapped_column(Text, nullable=True)
    sync: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    local_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    origin: Mapped[str] = mapped_column(
        Text, nullable=False, default="manual", server_default=text("'manual'")
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="draft", server_default=text("'draft'")
    )
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    needs_reexport: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    created_at: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[int] = mapped_column(Integer, nullable=False)

    __mapper_args__ = {"version_id_col": revision}


class ObjectRow(Base):
    """``objects``: the known-remote-object cache keyed by (profile, key)."""

    __tablename__ = "objects"
    __table_args__ = (
        CheckConstraint("key <> ''", name="ck_objects_key"),
        CheckConstraint("size IS NULL OR size >= 0", name="ck_objects_size"),
        CheckConstraint("etag IS NULL OR etag <> ''", name="ck_objects_etag"),
        CheckConstraint(
            "checksum_sha256 IS NULL OR (length(checksum_sha256) = 64"
            " AND checksum_sha256 NOT GLOB '*[^0-9a-f]*')",
            name="ck_objects_checksum_sha256",
        ),
        CheckConstraint(
            "checksum_level IN ('none', 'full_object', 'composite', 'local_only')",
            name="ck_objects_checksum_level",
        ),
        CheckConstraint(
            "state IN ('unknown', 'pending', 'uploaded', 'failed', 'corrupt')",
            name="ck_objects_state",
        ),
        CheckConstraint(
            "drift IN ('unknown', 'clean', 'remote-missing', 'remote-drift')",
            name="ck_objects_drift",
        ),
        CheckConstraint("revision >= 1", name="ck_objects_revision"),
        {"sqlite_with_rowid": False},
    )

    profile_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("profiles.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    etag: Mapped[str | None] = mapped_column(Text, nullable=True)
    checksum_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    checksum_level: Mapped[str] = mapped_column(
        Text, nullable=False, default="none", server_default=text("'none'")
    )
    last_modified: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_seen_at: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(
        Text, nullable=False, default="unknown", server_default=text("'unknown'")
    )
    drift: Mapped[str] = mapped_column(
        Text, nullable=False, default="unknown", server_default=text("'unknown'")
    )
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )

    __mapper_args__ = {"version_id_col": revision}


class UploadSessionRow(Base):
    """``upload_sessions``: resumable multipart sessions."""

    __tablename__ = "upload_sessions"
    __table_args__ = (
        CheckConstraint("key <> ''", name="ck_sessions_key"),
        CheckConstraint("size > 0", name="ck_sessions_size"),
        CheckConstraint(
            "length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'",
            name="ck_sessions_sha256",
        ),
        CheckConstraint("upload_id <> ''", name="ck_sessions_upload_id"),
        CheckConstraint("part_size >= 16777216", name="ck_sessions_part_size"),
        CheckConstraint(
            "state IN ('pending', 'uploading', 'completing', 'completed',"
            " 'aborted', 'expired')",
            name="ck_sessions_state",
        ),
        CheckConstraint("attempts >= 0", name="ck_sessions_attempts"),
        CheckConstraint("revision >= 1", name="ck_sessions_revision"),
        CheckConstraint("size <= part_size * 10000", name="ck_sessions_size_limit"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    profile_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("profiles.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(Text, nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    upload_id: Mapped[str] = mapped_column(Text, nullable=False)
    part_size: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(
        Text, nullable=False, default="pending", server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    created_at: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )

    __mapper_args__ = {"version_id_col": revision}


class UploadPartRow(Base):
    """``upload_parts``: one part of a multipart session."""

    __tablename__ = "upload_parts"
    __table_args__ = (
        CheckConstraint(
            "part_number BETWEEN 1 AND 10000", name="ck_parts_part_number"
        ),
        CheckConstraint(
            "checksum_sha256 IS NULL OR (length(checksum_sha256) = 64"
            " AND checksum_sha256 NOT GLOB '*[^0-9a-f]*')",
            name="ck_parts_checksum_sha256",
        ),
        CheckConstraint("size > 0", name="ck_parts_size"),
        CheckConstraint(
            "state IN ('planned', 'uploading', 'uploaded', 'failed', 'unknown')",
            name="ck_parts_state",
        ),
        CheckConstraint("revision >= 1", name="ck_parts_revision"),
        CheckConstraint(
            "state <> 'uploaded' OR etag <> ''", name="ck_parts_uploaded_etag"
        ),
        {"sqlite_with_rowid": False},
    )

    session_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("upload_sessions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    part_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    etag: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    checksum_sha256: Mapped[str | None] = mapped_column(Text, nullable=True)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(
        Text, nullable=False, default="planned", server_default=text("'planned'")
    )
    updated_at: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )

    __mapper_args__ = {"version_id_col": revision}


class SchemaMigrationRow(Base):
    """``schema_migrations``: DDL checksum audit trail (no optimistic lock)."""

    __tablename__ = "schema_migrations"
    __table_args__ = ({"sqlite_with_rowid": False},)

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    applied_at: Mapped[int] = mapped_column(Integer, nullable=False)
    app_version: Mapped[str] = mapped_column(Text, nullable=False)
    checksum: Mapped[str] = mapped_column(Text, nullable=False)


# --------------------------------------------------------------------------- #
# The seven explicit indexes from DOMAIN-MODEL section 6.2.
# The partial-index predicate is a SQLAlchemy expression (never literal SQL).
# --------------------------------------------------------------------------- #
idx_profile_capability_degraded_profile = Index(
    "idx_profile_capability_degraded_profile",
    ProfileCapabilityDegradedRow.profile_id,
)
idx_entries_profile_status = Index(
    "idx_entries_profile_status",
    EntryRow.profile_id,
    EntryRow.status,
    EntryRow.sync,
)
idx_entries_profile_key = Index(
    "idx_entries_profile_key", EntryRow.profile_id, EntryRow.key
)
idx_entries_profile_dest = Index(
    "idx_entries_profile_dest", EntryRow.profile_id, EntryRow.dest
)
ux_upload_sessions_resumable = Index(
    "ux_upload_sessions_resumable",
    UploadSessionRow.profile_id,
    UploadSessionRow.key,
    UploadSessionRow.sha256,
    unique=True,
    sqlite_where=UploadSessionRow.state.in_(ACTIVE_SESSION_STATES),
)
idx_upload_sessions_profile_state = Index(
    "idx_upload_sessions_profile_state",
    UploadSessionRow.profile_id,
    UploadSessionRow.state,
)
ux_upload_sessions_upload_id = Index(
    "ux_upload_sessions_upload_id",
    UploadSessionRow.upload_id,
    unique=True,
)

ALL_INDEXES: tuple[Index, ...] = (
    idx_profile_capability_degraded_profile,
    idx_entries_profile_status,
    idx_entries_profile_key,
    idx_entries_profile_dest,
    ux_upload_sessions_resumable,
    idx_upload_sessions_profile_state,
    ux_upload_sessions_upload_id,
)

#: Documented table order (DOMAIN-MODEL section 6.3); the physical set is the
#: same eight tables, never a settings/plugin/log/event table.
TABLE_NAMES: tuple[str, ...] = (
    "profiles",
    "profile_capabilities",
    "profile_capability_degraded",
    "entries",
    "objects",
    "upload_sessions",
    "upload_parts",
    "schema_migrations",
)

INDEX_NAMES: tuple[str, ...] = tuple(index.name or "" for index in ALL_INDEXES)

#: Tables carrying the optimistic-lock ``revision`` column.
MUTABLE_TABLE_NAMES: tuple[str, ...] = (
    "profiles",
    "profile_capabilities",
    "entries",
    "objects",
    "upload_sessions",
    "upload_parts",
)


def compiled_ddl() -> tuple[str, ...]:
    """The complete v1 DDL as compiled by the SQLite dialect.

    ``CREATE TABLE``/``CREATE INDEX`` statements come from the ORM metadata, so
    there is exactly one schema source.  The deterministic concatenation is
    what ``schema_migrations.checksum`` records.
    """
    dialect = sqlite_dialect.dialect()
    statements: list[str] = []
    for table in sorted(Base.metadata.tables.values(), key=lambda item: item.name):
        statements.append(
            str(CreateTable(table).compile(dialect=dialect)).strip()
        )
    for index in sorted(ALL_INDEXES, key=lambda item: item.name or ""):
        statements.append(
            str(CreateIndex(index).compile(dialect=dialect)).strip()
        )
    return tuple(statements)


def ddl_checksum() -> str:
    """sha256 over :func:`compiled_ddl` (stored in ``schema_migrations``)."""
    return sha256("\n".join(compiled_ddl()).encode("utf-8")).hexdigest()


DDL_CHECKSUM: str = ddl_checksum()


__all__ = [
    "ACTIVE_SESSION_STATES",
    "ALL_INDEXES",
    "Base",
    "DDL_CHECKSUM",
    "EntryRow",
    "INDEX_NAMES",
    "MUTABLE_TABLE_NAMES",
    "ObjectRow",
    "ProfileCapabilityDegradedRow",
    "ProfileCapabilityRow",
    "ProfileRow",
    "SchemaMigrationRow",
    "TABLE_NAMES",
    "UploadPartRow",
    "UploadSessionRow",
    "compiled_ddl",
    "ddl_checksum",
]
