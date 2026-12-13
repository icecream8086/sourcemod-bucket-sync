"""SQLite engine factories and the only dialect-level plumbing we allow.

Data access goes through ORM sessions (see ``repositories.py``); this module is
limited to the exceptions the user contract permits:

* PRAGMAs (``foreign_keys``, ``busy_timeout``, ``query_only``, ``journal_mode``,
  ``synchronous``, ``user_version``);
* ``BEGIN IMMEDIATE`` for the single writer thread;
* engine/session construction.

Three engines share one database file:

``control``  short-lived, used for PRAGMAs and schema-version reads at startup;
``writer``   one connection owning every write transaction (``BEGIN IMMEDIATE``);
``reader``   ``PRAGMA query_only=ON`` connections opened per ``read()`` call.

Keeping the writer and reader engines separate matters: the ``begin`` event that
emits ``BEGIN IMMEDIATE`` must never fire on a reader connection.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Final

from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S: Final[float] = 5.0
BUSY_TIMEOUT_MS: Final[int] = 5000

#: Allowlisted PRAGMA readers. Every entry is a literal statement (no string
#: interpolation), so ``read_pragma`` can never smuggle arbitrary SQL.
_PRAGMA_READERS: Final[dict[str, Callable[[Connection], Any]]] = {
    "journal_mode": lambda connection: connection.exec_driver_sql(
        "PRAGMA journal_mode"
    ).scalar(),
    "foreign_keys": lambda connection: connection.exec_driver_sql(
        "PRAGMA foreign_keys"
    ).scalar(),
    "busy_timeout": lambda connection: connection.exec_driver_sql(
        "PRAGMA busy_timeout"
    ).scalar(),
    "synchronous": lambda connection: connection.exec_driver_sql(
        "PRAGMA synchronous"
    ).scalar(),
    "query_only": lambda connection: connection.exec_driver_sql(
        "PRAGMA query_only"
    ).scalar(),
    "user_version": lambda connection: connection.exec_driver_sql(
        "PRAGMA user_version"
    ).scalar(),
}


def database_url(path: str | Path) -> str:
    """SQLite SQLAlchemy URL for an absolute (Windows or POSIX) path."""
    return f"sqlite+pysqlite:///{Path(path).as_posix()}"


def _new_engine(path: str | Path) -> Engine:
    return create_engine(
        database_url(path),
        connect_args={"timeout": CONNECT_TIMEOUT_S, "check_same_thread": False},
    )


def _install_connect_pragmas(engine: Engine, *, query_only: bool) -> None:
    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, connection_record) -> None:  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON")
            cursor.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
            # WAL + NORMAL is the documented durability trade-off; synchronous
            # is a per-connection setting, so it must be applied on every
            # connect, not only once at migration time.
            cursor.execute("PRAGMA synchronous = NORMAL")
            if query_only:
                cursor.execute("PRAGMA query_only = ON")
        finally:
            cursor.close()


def create_control_engine(path: str | Path) -> Engine:
    """Short-lived engine for PRAGMA reads/writes at startup (no BEGIN hook)."""
    engine = _new_engine(path)
    _install_connect_pragmas(engine, query_only=False)
    return engine


def create_writer_engine(path: str | Path) -> Engine:
    """The single-writer engine: every transaction starts ``BEGIN IMMEDIATE``."""
    engine = _new_engine(path)
    _install_connect_pragmas(engine, query_only=False)

    @event.listens_for(engine, "begin")
    def _begin_immediate(connection) -> None:  # noqa: ANN001
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def create_reader_engine(path: str | Path) -> Engine:
    """Read-only engine: each pooled connection is ``query_only=ON``."""
    engine = _new_engine(path)
    _install_connect_pragmas(engine, query_only=True)
    return engine


def new_session(engine: Engine) -> Session:
    """ORM session with post-commit attribute access (repositories read back)."""
    return Session(bind=engine, expire_on_commit=False)


def _autocommit_connection(engine: Engine):
    return engine.connect().execution_options(isolation_level="AUTOCOMMIT")


def enable_wal(engine: Engine) -> str:
    """Switch the database to WAL; return the effective journal mode."""
    with _autocommit_connection(engine) as connection:
        mode = connection.exec_driver_sql("PRAGMA journal_mode = WAL").scalar()
    return "" if mode is None else str(mode).lower()


def read_pragma(engine: Engine, name: str) -> str:
    """Read one allowlisted PRAGMA value (schema diagnostics/tests)."""
    try:
        reader = _PRAGMA_READERS[name]
    except KeyError as exc:  # pragma: no cover - programming error
        raise ValueError(f"PRAGMA {name!r} is not allowlisted") from exc
    with _autocommit_connection(engine) as connection:
        value = reader(connection)
    return "" if value is None else str(value).lower()


def read_user_version(engine: Engine) -> int:
    """Authoritative schema version (``PRAGMA user_version``)."""
    return int(read_pragma(engine, "user_version") or 0)


def set_user_version(connection, version: int) -> None:
    """Write ``PRAGMA user_version`` (last step of a migration)."""
    connection.exec_driver_sql(f"PRAGMA user_version = {int(version)}")


def checkpoint_wal(engine: Engine) -> None:
    """Fold the write-ahead log into the main file before backing it up."""
    with _autocommit_connection(engine) as connection:
        connection.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)").first()


__all__ = [
    "BUSY_TIMEOUT_MS",
    "CONNECT_TIMEOUT_S",
    "checkpoint_wal",
    "create_control_engine",
    "create_reader_engine",
    "create_writer_engine",
    "database_url",
    "enable_wal",
    "new_session",
    "read_pragma",
    "read_user_version",
    "set_user_version",
]
