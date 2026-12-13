"""Workspace catalog persistence adapter: SQLAlchemy 2.0 ORM + optimistic locks.

Only this package may open the workspace database.  Everything above it talks to
``ports.catalog.CatalogStore``; configuration, UI preferences, plugin state and
logs deliberately live outside the database (ARCHITECTURE section 7).

Schema description lives in :mod:`...catalog.orm` (declarative classes, indexes,
compiled-DDL checksum); data access lives in :mod:`...catalog.repositories`.
There is no hand-written data SQL in this package — see
``tests/test_catalog_orm_policy.py``.
"""

from __future__ import annotations

from .engine import (
    BUSY_TIMEOUT_MS,
    CONNECT_TIMEOUT_S,
    checkpoint_wal,
    create_control_engine,
    create_reader_engine,
    create_writer_engine,
    database_url,
    enable_wal,
    new_session,
    read_pragma,
    read_user_version,
    set_user_version,
)
from .migrations import (
    MIGRATIONS,
    SCHEMA_VERSION,
    Migration,
    audit_rows,
    backup_database,
    initialize_database,
    migration_checksums,
)
from .orm import (
    ACTIVE_SESSION_STATES,
    ALL_INDEXES,
    DDL_CHECKSUM,
    INDEX_NAMES,
    MUTABLE_TABLE_NAMES,
    TABLE_NAMES,
    Base,
    EntryRow,
    ObjectRow,
    ProfileCapabilityDegradedRow,
    ProfileCapabilityRow,
    ProfileRow,
    SchemaMigrationRow,
    UploadPartRow,
    UploadSessionRow,
    compiled_ddl,
    ddl_checksum,
)
from .repositories import (
    CapabilityRepositoryImpl,
    EntryRepositoryImpl,
    ObjectRepositoryImpl,
    ProfileRepositoryImpl,
    SqliteCatalogSession,
    UploadPartRepositoryImpl,
    UploadRepositoryImpl,
    build_session,
    from_ms,
    to_ms,
    to_storage_error,
)
from .sqlite_catalog import CatalogWriter, SqliteCatalog, open_catalog

__all__ = [
    "ACTIVE_SESSION_STATES",
    "ALL_INDEXES",
    "BUSY_TIMEOUT_MS",
    "Base",
    "CONNECT_TIMEOUT_S",
    "CapabilityRepositoryImpl",
    "CatalogWriter",
    "DDL_CHECKSUM",
    "EntryRepositoryImpl",
    "EntryRow",
    "INDEX_NAMES",
    "MIGRATIONS",
    "MUTABLE_TABLE_NAMES",
    "Migration",
    "ObjectRepositoryImpl",
    "ObjectRow",
    "ProfileCapabilityDegradedRow",
    "ProfileCapabilityRow",
    "ProfileRepositoryImpl",
    "ProfileRow",
    "SCHEMA_VERSION",
    "SchemaMigrationRow",
    "SqliteCatalog",
    "SqliteCatalogSession",
    "TABLE_NAMES",
    "UploadPartRepositoryImpl",
    "UploadPartRow",
    "UploadRepositoryImpl",
    "UploadSessionRow",
    "audit_rows",
    "backup_database",
    "build_session",
    "checkpoint_wal",
    "compiled_ddl",
    "create_control_engine",
    "create_reader_engine",
    "create_writer_engine",
    "database_url",
    "ddl_checksum",
    "enable_wal",
    "from_ms",
    "initialize_database",
    "migration_checksums",
    "new_session",
    "open_catalog",
    "read_pragma",
    "read_user_version",
    "set_user_version",
    "to_ms",
    "to_storage_error",
]
