"""``CatalogStore`` over SQLAlchemy: one writer thread, per-call read sessions.

* Writes: a single dedicated thread owns the writer engine (every transaction is
  ``BEGIN IMMEDIATE``); callbacks run inside one ORM :class:`Session`.
* Reads: each ``read()`` opens its own ``PRAGMA query_only=ON`` session; under
  WAL these never block the writer and can never write.
* Reentrant ``write()`` from inside a write callback is refused instead of
  deadlocking the writer thread.

No SQL strings live here: data access goes through the repositories' ORM
expressions, and only PRAGMAs/``user_version``/``BEGIN IMMEDIATE`` use the
dialect-level escape hatches in :mod:`...catalog.engine`.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, TypeVar

from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ...constants import APP_VERSION
from ...domain.errors import RevisionConflict, StorageError
from .engine import (
    create_control_engine,
    create_reader_engine,
    create_writer_engine,
    new_session,
    read_user_version,
)
from .migrations import SCHEMA_VERSION, initialize_database
from .repositories import SqliteCatalogSession, build_session, to_storage_error

logger = logging.getLogger(__name__)

T = TypeVar("T")

_WRITER_THREAD_NAME = "T-catalog-writer"


class _WriteJob:
    """One queued write callback plus its completion signal."""

    __slots__ = ("fn", "event", "value", "error")

    def __init__(self, fn: Callable[[SqliteCatalogSession], object]) -> None:
        self.fn = fn
        self.event = threading.Event()
        self.value: object = None
        self.error: BaseException | None = None


def _wrap(exc: BaseException) -> BaseException:
    if isinstance(exc, (StorageError, RevisionConflict)):
        return exc
    if isinstance(exc, SQLAlchemyError):
        return to_storage_error(exc)
    return exc


class CatalogWriter:
    """The single write thread (DOMAIN-MODEL section 6.4).

    ``submit(fn)`` blocks the caller until the callback ran inside its own
    ``BEGIN IMMEDIATE`` transaction and the session committed (or rolled back).
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._queue: queue.Queue[_WriteJob | None] = queue.Queue()
        self._closed = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name=_WRITER_THREAD_NAME, daemon=True
        )
        self._thread.start()

    def submit(self, fn: Callable[[SqliteCatalogSession], T]) -> T:
        if self._closed.is_set():
            raise StorageError("catalog writer is closed", code="STORE_CLOSED")
        if threading.current_thread() is self._thread:
            raise StorageError(
                "catalog.write() must not be called from inside a write callback",
                code="STORE_REENTRANT_WRITE",
            )
        job = _WriteJob(fn)
        self._queue.put(job)
        job.event.wait()
        if job.error is not None:
            raise job.error
        return job.value  # type: ignore[return-value]

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        self._queue.put(None)
        self._thread.join(timeout=10)
        if self._thread.is_alive():  # pragma: no cover - defensive
            logger.warning("store.writer.close_timeout")

    # -- writer thread ----------------------------------------------------- #
    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            self._execute(job)

    def _execute(self, job: _WriteJob) -> None:
        session: Session | None = None
        try:
            session = new_session(self._engine)
            try:
                job.value = job.fn(SqliteCatalogSession(session))
                session.commit()
            except BaseException as exc:
                self._rollback(session)
                job.error = _wrap(exc)
        finally:
            if session is not None:
                session.close()
            job.event.set()

    @staticmethod
    def _rollback(session: Session) -> None:
        try:
            session.rollback()
        except SQLAlchemyError:  # pragma: no cover - connection already dead
            pass


class SqliteCatalog:
    """``ports.catalog.CatalogStore`` backed by ``workspace.sqlite`` via the ORM.

    ``read_only=True`` opens an existing file without migrating and refuses
    writes (used for ``STORE_SCHEMA_TOO_NEW`` / multi-process browsing).
    """

    def __init__(
        self,
        db_path: str | os.PathLike[str],
        *,
        app_version: str = APP_VERSION,
        read_only: bool = False,
    ) -> None:
        self._path = Path(db_path)
        self._read_only = read_only
        self._closed = False
        self._writer: CatalogWriter | None = None
        self._writer_engine: Engine | None = None
        self._reader_engine: Engine | None = None
        self._control_engine: Engine | None = None
        if read_only:
            self._open_read_only()
        else:
            self._open_read_write(app_version=app_version)

    # -- startup ----------------------------------------------------------- #
    def _open_read_only(self) -> None:
        if not self._path.exists():
            self._closed = True
            raise StorageError(
                f"workspace does not exist: {self._path}",
                code="STORE_READ",
                path=str(self._path),
            )
        engine = create_reader_engine(self._path)
        self._reader_engine = engine
        try:
            self._schema_version = read_user_version(engine)
        except SQLAlchemyError as exc:
            self.close()
            raise StorageError(
                f"cannot open workspace read-only: {exc}",
                code="STORE_READ",
                path=str(self._path),
                cause=exc,
            ) from exc

    def _open_read_write(self, *, app_version: str) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        control = create_control_engine(self._path)
        writer_engine = create_writer_engine(self._path)
        self._control_engine = control
        self._writer_engine = writer_engine
        try:
            self._schema_version = initialize_database(
                control, writer_engine, self._path, app_version=app_version
            )
        except BaseException:
            self._closed = True
            self._dispose_engines()
            raise
        finally:
            if self._control_engine is not None:
                self._control_engine.dispose()
                self._control_engine = None
        self._reader_engine = create_reader_engine(self._path)
        self._writer = CatalogWriter(writer_engine)

    def _dispose_engines(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None
        for name in ("_writer_engine", "_reader_engine", "_control_engine"):
            engine = getattr(self, name, None)
            if engine is not None:
                engine.dispose()
                setattr(self, name, None)

    # -- CatalogStore protocol -------------------------------------------- #
    @property
    def schema_version(self) -> int:
        return self._schema_version

    @property
    def path(self) -> Path:
        return self._path

    @property
    def read_only(self) -> bool:
        return self._read_only

    @property
    def reader_engine(self) -> Engine | None:
        """Diagnostics-only handle (used by schema self-checks)."""
        return self._reader_engine

    @property
    def writer_engine(self) -> Engine | None:
        """Diagnostics-only handle (statement-capture tests)."""
        return self._writer_engine

    @contextmanager
    def read(self) -> Iterator[SqliteCatalogSession]:
        if self._closed:
            raise StorageError("catalog is closed", code="STORE_CLOSED")
        engine = self._reader_engine
        if engine is None:  # pragma: no cover - defensive
            raise StorageError("catalog has no reader engine", code="STORE_READ")
        with engine.connect() as connection:
            session = Session(bind=connection, expire_on_commit=False)
            try:
                yield build_session(session)
            finally:
                session.close()

    def write(self, fn: Callable[[SqliteCatalogSession], T]) -> T:
        if self._closed:
            raise StorageError("catalog is closed", code="STORE_CLOSED")
        if self._read_only or self._writer is None:
            raise StorageError(
                "catalog is open read-only",
                code="STORE_READ_ONLY",
                path=str(self._path),
            )
        return self._writer.submit(fn)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._dispose_engines()

    def __enter__(self) -> "SqliteCatalog":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def __del__(self) -> None:  # pragma: no cover - safety net only
        try:
            self.close()
        except Exception:
            pass


def open_catalog(
    path: str | os.PathLike[str], *, read_only: bool = False
) -> SqliteCatalog:
    """Open (and migrate if needed) the workspace catalog at ``path``."""
    return SqliteCatalog(path, read_only=read_only)


__all__ = [
    "CatalogWriter",
    "SCHEMA_VERSION",
    "SqliteCatalog",
    "open_catalog",
]
