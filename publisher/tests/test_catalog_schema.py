"""Physical schema snapshot: ORM metadata is the only DDL source.

Asserts the eight entity tables, the seven explicit indexes, the optimistic-lock
``revision`` columns, the SQLite affordances (``AUTOINCREMENT``, ``WITHOUT
ROWID``, cascading FKs, partial unique index) and the migration machinery
(``user_version``, audit checksum, backup/restore, too-new refusal).

All inspection goes through SQLAlchemy (``inspect()`` / ORM metadata), so even
the tests contain no raw data SQL.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import func, inspect as sa_inspect, select
from sqlalchemy.exc import SQLAlchemyError

from bucket_publisher.constants import SCHEMA_VERSION as CONSTANT_SCHEMA_VERSION
from bucket_publisher.domain.errors import StorageError
from bucket_publisher.domain.models import BucketProfile
from bucket_publisher.infrastructure.catalog import (
    DDL_CHECKSUM,
    INDEX_NAMES,
    MIGRATIONS,
    MUTABLE_TABLE_NAMES,
    SCHEMA_VERSION,
    TABLE_NAMES,
    Base,
    ProfileRow,
    SchemaMigrationRow,
    SqliteCatalog,
    backup_database,
    compiled_ddl,
    create_control_engine,
    create_reader_engine,
    create_writer_engine,
    initialize_database,
    migration_checksums,
    new_session,
    read_pragma,
    read_user_version,
)

FORBIDDEN_TABLE_SUBSTRINGS = (
    "settings",
    "plugin",
    "log",
    "event",
    "error",
    "json",
    "kv",
)

NOW = datetime(2026, 3, 4, 5, 6, 7, 8000, tzinfo=timezone.utc)


@pytest.fixture()
def workspace(tmp_path: Path) -> SqliteCatalog:
    store = SqliteCatalog(tmp_path / "workspace.sqlite")
    yield store
    store.close()


def _inspector(store: SqliteCatalog):
    return sa_inspect(store.reader_engine)


def _all_index_names(store: SqliteCatalog) -> list[str]:
    inspector = _inspector(store)
    names: list[str] = []
    for table in inspector.get_table_names():
        names.extend(index["name"] for index in inspector.get_indexes(table))
    return sorted(names)


# --------------------------------------------------------------------------- #
# metadata / table semantics
# --------------------------------------------------------------------------- #
def test_schema_version_is_one() -> None:
    assert SCHEMA_VERSION == 1
    assert CONSTANT_SCHEMA_VERSION == SCHEMA_VERSION
    assert [migration.version for migration in MIGRATIONS] == [1]


def test_metadata_declares_exactly_eight_tables() -> None:
    assert set(Base.metadata.tables) == set(TABLE_NAMES)
    assert len(Base.metadata.tables) == 8
    assert len(TABLE_NAMES) == 8


def test_database_has_exactly_eight_entity_tables(workspace: SqliteCatalog) -> None:
    assert workspace.schema_version == 1
    assert sorted(_inspector(workspace).get_table_names()) == sorted(TABLE_NAMES)


def test_no_settings_plugin_or_log_table(tmp_path: Path) -> None:
    store = SqliteCatalog(tmp_path / "workspace.sqlite")
    try:
        names = _inspector(store).get_table_names()
    finally:
        store.close()
    for name in names:
        for needle in FORBIDDEN_TABLE_SUBSTRINGS:
            assert needle not in name, f"forbidden table name {name!r}"
    assert set(names).isdisjoint({"settings", "settings_kv", "plugin_state", "log", "event"})


def test_seven_explicit_indexes(workspace: SqliteCatalog) -> None:
    names = _all_index_names(workspace)
    assert len(names) == 7
    assert names == sorted(INDEX_NAMES)
    inspector = _inspector(workspace)
    unique = {
        index["name"]: bool(index.get("unique"))
        for table in inspector.get_table_names()
        for index in inspector.get_indexes(table)
    }
    assert unique["ux_upload_sessions_resumable"] is True
    assert unique["ux_upload_sessions_upload_id"] is True
    assert unique["idx_entries_profile_status"] is False


def test_revision_columns_on_mutable_tables(workspace: SqliteCatalog) -> None:
    inspector = _inspector(workspace)
    for table in MUTABLE_TABLE_NAMES:
        columns = {column["name"]: column for column in inspector.get_columns(table)}
        assert "revision" in columns, f"{table} is missing the revision column"
        revision = columns["revision"]
        assert revision["nullable"] is False
        assert str(revision["default"]) == "1"
    for table in ("schema_migrations", "profile_capability_degraded"):
        column_names = {column["name"] for column in inspector.get_columns(table)}
        assert "revision" not in column_names


def test_entries_column_snapshot(workspace: SqliteCatalog) -> None:
    columns = [
        column["name"] for column in _inspector(workspace).get_columns("entries")
    ]
    assert columns == [
        "id",
        "profile_id",
        "key",
        "dest",
        "sync",
        "sha256",
        "local_path",
        "size",
        "origin",
        "status",
        "revision",
        "needs_reexport",
        "created_at",
        "updated_at",
    ]


def test_compiled_ddl_preserves_sqlite_affordances() -> None:
    ddl = "\n".join(compiled_ddl())
    assert len(compiled_ddl()) == 8 + 7
    assert ddl.count("CREATE TABLE") == 8
    assert len(re.findall(r"CREATE (?:UNIQUE )?INDEX", ddl)) == 7
    # Domain-MODEL 6.3: three AUTOINCREMENT tables and four WITHOUT ROWID tables.
    assert ddl.count("AUTOINCREMENT") == 3
    assert ddl.count("WITHOUT ROWID") == 4
    assert ddl.count("ON DELETE CASCADE") == 6
    # Partial unique index predicate is generated from a SQLAlchemy expression.
    partial = next(
        statement
        for statement in compiled_ddl()
        if statement.startswith("CREATE UNIQUE INDEX ux_upload_sessions_resumable")
    )
    assert "WHERE state IN (" in partial
    assert "'pending'" in partial
    assert DDL_CHECKSUM == migration_checksums()[1]
    assert len(DDL_CHECKSUM) == 64


def test_schema_migrations_audit_row(workspace: SqliteCatalog) -> None:
    with new_session(workspace.reader_engine) as session:
        rows = session.scalars(select(SchemaMigrationRow)).all()
    assert [row.version for row in rows] == [1]
    row = rows[0]
    assert row.checksum == DDL_CHECKSUM
    assert isinstance(row.applied_at, int)
    assert row.applied_at > 0
    assert row.app_version


# --------------------------------------------------------------------------- #
# PRAGMAs / engines
# --------------------------------------------------------------------------- #
def test_user_version_and_connection_pragmas(workspace: SqliteCatalog) -> None:
    engine = workspace.reader_engine
    assert read_user_version(engine) == 1
    assert read_pragma(engine, "journal_mode") == "wal"
    assert read_pragma(engine, "foreign_keys") == "1"
    assert read_pragma(engine, "busy_timeout") == "5000"
    assert read_pragma(engine, "synchronous") == "1"  # NORMAL
    assert read_pragma(engine, "query_only") == "1"


def test_writer_transactions_start_with_begin_immediate(tmp_path: Path) -> None:
    from sqlalchemy import event, literal

    engine = create_writer_engine(tmp_path / "writer.sqlite")
    statements: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def _capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    try:
        with engine.begin() as connection:
            connection.execute(select(literal(1)))
    finally:
        engine.dispose()
    assert "BEGIN IMMEDIATE" in statements


def test_refuses_database_from_a_newer_app(tmp_path: Path) -> None:
    path = tmp_path / "workspace.sqlite"
    control = create_control_engine(path)
    try:
        with control.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.exec_driver_sql("PRAGMA user_version = 2")
    finally:
        control.dispose()
    with pytest.raises(StorageError) as caught:
        SqliteCatalog(path)
    assert caught.value.code == "STORE_SCHEMA_TOO_NEW"


def test_catalog_can_open_existing_workspace_read_only(tmp_path: Path) -> None:
    path = tmp_path / "workspace.sqlite"
    store = SqliteCatalog(path)
    try:
        store.write(
            lambda session: session.profiles.insert(
                BucketProfile(
                    name="main",
                    endpoint="http://127.0.0.1:9000",
                    region="us-east-1",
                    bucket="bucket-a",
                ),
                now=datetime.now(timezone.utc),
            )
        )
    finally:
        store.close()

    read_only = SqliteCatalog(path, read_only=True)
    try:
        assert read_only.read_only is True
        assert read_only.schema_version == 1
        with read_only.read() as session:
            assert len(session.profiles.list()) == 1
        with pytest.raises(StorageError) as caught:
            read_only.write(lambda session: None)
        assert caught.value.code == "STORE_READ_ONLY"
    finally:
        read_only.close()


# --------------------------------------------------------------------------- #
# migration safety
# --------------------------------------------------------------------------- #
def test_backup_helper_copies_database(tmp_path: Path) -> None:
    path = tmp_path / "workspace.sqlite"
    store = SqliteCatalog(path)
    store.close()
    original = path.read_bytes()
    backup = backup_database(path, 1)
    assert backup.name == "workspace.sqlite.bak.v1"
    assert backup.read_bytes() == original


def test_failed_migration_restores_backup_and_keeps_failed_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bucket_publisher.infrastructure.catalog import migrations as migrations_module

    path = tmp_path / "workspace.sqlite"
    store = SqliteCatalog(path)
    try:
        store.write(
            lambda session: session.profiles.insert(
                BucketProfile(
                    name="main",
                    endpoint="http://127.0.0.1:9000",
                    region="us-east-1",
                    bucket="bucket-a",
                ),
                now=datetime.now(timezone.utc),
            )
        )
    finally:
        store.close()

    def exploding_migration(connection) -> None:
        raise RuntimeError("simulated migration failure")

    fake_v2 = migrations_module.Migration(
        version=2, apply=exploding_migration, checksum="f" * 64
    )
    monkeypatch.setattr(
        migrations_module, "MIGRATIONS", (*migrations_module.MIGRATIONS, fake_v2)
    )
    monkeypatch.setattr(migrations_module, "SCHEMA_VERSION", 2)

    control = create_control_engine(path)
    writer = create_writer_engine(path)
    try:
        with pytest.raises(RuntimeError):
            initialize_database(control, writer, path)
    finally:
        control.dispose()
        writer.dispose()

    assert path.with_name("workspace.sqlite.bak.v1").exists()
    assert path.with_name("workspace.sqlite.failed").exists()

    reader = create_reader_engine(path)
    try:
        assert read_user_version(reader) == 1
        with new_session(reader) as session:
            count = session.scalar(
                select(func.count()).select_from(ProfileRow)
            )
        assert count == 1
    finally:
        reader.dispose()
