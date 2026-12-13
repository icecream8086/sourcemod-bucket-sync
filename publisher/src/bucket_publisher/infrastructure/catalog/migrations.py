"""Schema migrations for the workspace catalog (SQLAlchemy metadata only).

v1 is created with :meth:`sqlalchemy.MetaData.create_all` from the ORM mappings
in :mod:`...catalog.orm`; there is no raw ``CREATE`` string anywhere.  The
``schema_migrations.checksum`` column stores the sha256 of the *compiled* DDL
(``orm.DDL_CHECKSUM``) so a hand-edited schema is detectable.

Version authority is ``PRAGMA user_version``.  A database from a newer app is
refused with ``STORE_SCHEMA_TOO_NEW`` instead of being downgraded; an existing
file is copied to ``<name>.bak.v<from>`` before migrating, and a failed
migration keeps a ``.failed`` forensic copy and restores the backup.
"""

from __future__ import annotations

import logging
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Final, Iterable

from sqlalchemy import Connection, Engine, insert, select
from sqlalchemy.exc import SQLAlchemyError

from ...constants import APP_VERSION
from ...domain.errors import StorageError
from .engine import (
    checkpoint_wal,
    enable_wal,
    read_user_version,
    set_user_version,
)
from .orm import (
    DDL_CHECKSUM,
    Base,
    SchemaMigrationRow,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Migration:
    """One ``v(N-1) -> vN`` step; ``apply`` only touches DDL."""

    version: int
    apply: Callable[[Connection], None]
    checksum: str


def _migrate_v1(connection: Connection) -> None:
    """Create the eight entity tables and seven explicit indexes (ORM metadata)."""
    Base.metadata.create_all(connection)


MIGRATIONS: Final[tuple[Migration, ...]] = (
    Migration(version=1, apply=_migrate_v1, checksum=DDL_CHECKSUM),
)

SCHEMA_VERSION: Final[int] = MIGRATIONS[-1].version


def _now_ms() -> int:
    return int(time.time() * 1000)


def _backup_path(db_path: Path, from_version: int) -> Path:
    return db_path.with_name(f"{db_path.name}.bak.v{from_version}")


def backup_database(db_path: str | Path, from_version: int) -> Path:
    """Copy the live database to ``<name>.bak.v<from_version>``."""
    source = Path(db_path)
    target = _backup_path(source, from_version)
    shutil.copy2(source, target)
    return target


def _prune_backups(db_path: Path, *, keep: int = 2) -> None:
    """Keep only the ``keep`` newest ``.bak.vN`` copies (DOMAIN-MODEL 6.5)."""
    backups = sorted(
        db_path.parent.glob(f"{db_path.name}.bak.v*"),
        key=lambda path: path.stat().st_mtime_ns,
        reverse=True,
    )
    for stale in backups[keep:]:
        try:
            stale.unlink()
        except OSError:  # pragma: no cover - best effort housekeeping
            logger.debug("store.backup.prune_failed path=%s", stale)


def _handle_failed_migration(db_path: Path, backup: Path | None) -> None:
    """Keep the broken file as ``.failed`` and restore the pre-migration copy."""
    failed = db_path.with_name(f"{db_path.name}.failed")
    try:
        if db_path.exists():
            shutil.copy2(db_path, failed)
    except OSError:  # pragma: no cover - diagnostics only
        logger.debug("store.migration.failed_copy_error path=%s", db_path)
    if backup is not None and backup.exists():
        try:
            shutil.copy2(backup, db_path)
        except OSError:  # pragma: no cover - diagnostics only
            logger.error("store.migration.restore_failed path=%s", db_path)


def _record_migration(connection: Connection, migration: Migration, *, app_version: str) -> None:
    connection.execute(
        insert(SchemaMigrationRow).values(
            version=migration.version,
            applied_at=_now_ms(),
            app_version=app_version,
            checksum=migration.checksum,
        )
    )


def _ensure_audit_row(writer_engine: Engine, *, app_version: str) -> None:
    """Make sure the current version has its ``schema_migrations`` row."""
    try:
        with writer_engine.begin() as connection:
            row = connection.execute(
                select(
                    SchemaMigrationRow.version, SchemaMigrationRow.checksum
                ).where(SchemaMigrationRow.version == SCHEMA_VERSION)
            ).first()
            if row is None:
                _record_migration(
                    connection, MIGRATIONS[-1], app_version=app_version
                )
            elif str(row[1]) != MIGRATIONS[-1].checksum:
                logger.warning(
                    "store.schema.checksum_mismatch version=%s", SCHEMA_VERSION
                )
    except SQLAlchemyError as exc:
        raise StorageError(
            "workspace is missing its schema audit trail",
            code="STORE_CORRUPT",
            cause=exc,
        ) from exc


def initialize_database(
    control_engine: Engine,
    writer_engine: Engine,
    db_path: str | Path,
    *,
    app_version: str = APP_VERSION,
) -> int:
    """Bring ``db_path`` to :data:`SCHEMA_VERSION`; return the schema version.

    New databases run the migrator from v1 (no "create latest only" shortcut).
    ``control_engine`` performs PRAGMA work; ``writer_engine`` owns the
    ``BEGIN IMMEDIATE`` transaction that applies each migration.
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = enable_wal(control_engine)
    if mode != "wal":
        logger.warning("store.wal_unavailable journal_mode=%s", mode)

    version = read_user_version(control_engine)
    if version > SCHEMA_VERSION:
        raise StorageError(
            f"workspace schema v{version} is newer than app schema v{SCHEMA_VERSION}",
            code="STORE_SCHEMA_TOO_NEW",
            path=str(path),
        )
    if version == SCHEMA_VERSION:
        _ensure_audit_row(writer_engine, app_version=app_version)
        return version

    backup: Path | None = None
    if version > 0 and path.exists():
        try:
            checkpoint_wal(control_engine)
        except SQLAlchemyError:  # pragma: no cover - busy/unsupported journal
            logger.warning("store.backup.checkpoint_failed path=%s", path)
        backup = backup_database(path, version)

    try:
        for migration in MIGRATIONS:
            if migration.version <= version:
                continue
            with writer_engine.begin() as connection:
                migration.apply(connection)
                _record_migration(connection, migration, app_version=app_version)
                # PRAGMA user_version is written last: it is the authoritative
                # marker and a crash before this line replays the migration.
                set_user_version(connection, migration.version)
            version = migration.version
    except BaseException as exc:
        _handle_failed_migration(path, backup)
        if isinstance(exc, SQLAlchemyError):
            raise StorageError(
                f"cannot migrate workspace: {exc}",
                code="STORE_IO",
                path=str(path),
                cause=exc,
            ) from exc
        raise

    _prune_backups(path)
    return version


def migration_checksums() -> dict[int, str]:
    """Expected DDL checksum per schema version (used for audit/diagnostics)."""
    return {migration.version: migration.checksum for migration in MIGRATIONS}


def audit_rows(connection: Connection) -> Iterable[tuple[int, int, str, str]]:
    """Yield ``(version, applied_at, app_version, checksum)`` audit rows."""
    rows = connection.execute(
        select(
            SchemaMigrationRow.version,
            SchemaMigrationRow.applied_at,
            SchemaMigrationRow.app_version,
            SchemaMigrationRow.checksum,
        ).order_by(SchemaMigrationRow.version)
    ).all()
    for row in rows:
        yield int(row[0]), int(row[1]), str(row[2]), str(row[3])


__all__ = [
    "MIGRATIONS",
    "SCHEMA_VERSION",
    "Migration",
    "audit_rows",
    "backup_database",
    "initialize_database",
    "migration_checksums",
]
