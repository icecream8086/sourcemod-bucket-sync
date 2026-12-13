"""Shared file-system primitives: atomic replace and a single-writer lock.

``atomic_write_bytes`` is the one implementation of the
``mkstemp(same dir) -> write -> flush -> fsync -> os.replace`` recipe
(DOMAIN-MODEL section 5.3 / ARCHITECTURE section 9).  ``ConfigStore``,
``UiSettings`` and the sync-map gateway all reuse it, so a fix to the Windows
retry policy or to the "old bytes survive a failed replace" guarantee lands in
exactly one place.

Nothing here imports ``tomllib``/``tomlkit``: this module only moves bytes.
"""

from __future__ import annotations

import errno
import logging
import os
import tempfile
import time
from pathlib import Path
from types import TracebackType
from typing import Final, Sequence

from ...domain.errors import StorageError

logger = logging.getLogger(__name__)

TEMP_PREFIX: Final[str] = ".bsp-tmp-"
TEMP_SUFFIX: Final[str] = ".tmp"


def atomic_write_bytes(
    path: str | os.PathLike[str],
    data: bytes,
    *,
    retry_delays: Sequence[float] = (),
    error_code: str = "EXPORT_ATOMIC_REPLACE_FAILED",
) -> int:
    """Write ``data`` to ``path`` atomically; return the number of attempts.

    The temporary file lives in the *same directory* as the target, because
    ``os.replace`` is only atomic within one file system.  The file is fsynced
    before the replace.  On failure the temporary file is removed and the old
    target keeps its bytes.

    ``retry_delays`` holds the sleeps between attempts (100/300/700 ms for the
    Windows "target held open by AV/Explorer" case); the first attempt is
    immediate.
    """
    target = os.fspath(path)
    parent = os.path.dirname(os.path.abspath(target)) or os.curdir
    os.makedirs(parent, exist_ok=True)
    payload = bytes(data)
    schedule = (0.0, *retry_delays)
    attempts = 0
    last_error: OSError | None = None
    for delay in schedule:
        if delay:
            time.sleep(delay)
        attempts += 1
        handle = None
        fd: int | None = None
        temp_path: str | None = None
        try:
            fd, temp_path = tempfile.mkstemp(
                dir=parent, prefix=TEMP_PREFIX, suffix=TEMP_SUFFIX
            )
            handle = os.fdopen(fd, "wb")
            fd = None
            with handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
            temp_path = None
            return attempts
        except OSError as exc:
            last_error = exc
            logger.debug("store.atomic_replace_failed target=%s error=%s", target, exc)
        finally:
            if fd is not None:  # pragma: no cover - os.fdopen only fails on OOM
                try:
                    os.close(fd)
                except OSError:
                    pass
            if temp_path is not None:
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
    raise StorageError(
        f"atomic replace failed after {attempts} attempt(s): {target}",
        code=error_code,
        path=target,
        cause=last_error,
    )


class FileLock:
    """Exclusive single-writer file lock (``msvcrt.locking`` / ``fcntl.flock``).

    Used for ``<workspace>/.lock`` and reusable by plugin state / gateway files.
    ``acquire`` never raises for contention; it returns ``False`` so the caller
    can fall back to read-only browsing (DOMAIN-MODEL section 6.4).
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self._path = Path(path)
        self._fd: int | None = None

    @property
    def path(self) -> Path:
        return self._path

    @property
    def locked(self) -> bool:
        return self._fd is not None

    def acquire(self, *, blocking: bool = False) -> bool:
        if self._fd is not None:
            return True
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            return False
        try:
            if os.name == "nt":  # pragma: no cover - exercised on Windows hosts
                import msvcrt

                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                    os.lseek(fd, 0, os.SEEK_SET)
                mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
                try:
                    msvcrt.locking(fd, mode, 1)
                except OSError:
                    os.close(fd)
                    return False
            else:  # pragma: no cover - POSIX path
                import fcntl

                flags = fcntl.LOCK_EX
                if not blocking:
                    flags |= fcntl.LOCK_NB
                try:
                    fcntl.flock(fd, flags)
                except OSError as exc:
                    os.close(fd)
                    if exc.errno in (errno.EACCES, errno.EAGAIN):
                        return False
                    raise
        except BaseException:  # pragma: no cover - defensive
            try:
                os.close(fd)
            except OSError:
                pass
            raise
        self._fd = fd
        return True

    def release(self) -> None:
        fd = self._fd
        if fd is None:
            return
        self._fd = None
        try:
            if os.name == "nt":  # pragma: no cover - exercised on Windows hosts
                import msvcrt

                try:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:  # pragma: no cover - POSIX path
                import fcntl

                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def __enter__(self) -> "FileLock":
        if not self.acquire(blocking=False):
            raise StorageError(
                f"workspace is locked by another process: {self._path}",
                code="STORE_BUSY",
                path=str(self._path),
            )
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()


__all__ = ["FileLock", "TEMP_PREFIX", "TEMP_SUFFIX", "atomic_write_bytes"]
