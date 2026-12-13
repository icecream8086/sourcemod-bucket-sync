"""Byte I/O gateway for ``sync_map.toml`` (``ports.sync_map.SyncMapGateway``).

Parsing and rendering belong to the exporter codec; this adapter only reads
bytes and performs the atomic replace.  The Windows retry policy (100/300/700
ms) and the "old file keeps its bytes" guarantee live in
:func:`...config.atomic.atomic_write_bytes`, so the exporter and the TOML
configuration files cannot drift apart.
"""

from __future__ import annotations

import logging
import os
from typing import Final, Sequence

from ...domain.errors import StorageError
from ..config.atomic import atomic_write_bytes

logger = logging.getLogger(__name__)

STORE_READ: Final[str] = "STORE_READ"
EXPORT_ATOMIC_REPLACE_FAILED: Final[str] = "EXPORT_ATOMIC_REPLACE_FAILED"
DEFAULT_RETRY_DELAYS: Final[tuple[float, ...]] = (0.1, 0.3, 0.7)


class TomlGateway:
    """``ports.sync_map.SyncMapGateway`` implementation."""

    def __init__(
        self, *, retry_delays: Sequence[float] = DEFAULT_RETRY_DELAYS
    ) -> None:
        self._retry_delays = tuple(float(delay) for delay in retry_delays)

    @property
    def retry_delays(self) -> tuple[float, ...]:
        return self._retry_delays

    def read_bytes(self, path: str) -> bytes:
        target = os.fspath(path)
        try:
            with open(target, "rb") as handle:
                return handle.read()
        except OSError as exc:
            raise StorageError(
                f"cannot read {target}: {exc}",
                code=STORE_READ,
                path=target,
                cause=exc,
            ) from exc

    def write_atomic(self, path: str, data: bytes) -> None:
        target = os.fspath(path)
        atomic_write_bytes(
            target,
            data,
            retry_delays=self._retry_delays,
            error_code=EXPORT_ATOMIC_REPLACE_FAILED,
        )

    def exists(self, path: str) -> bool:
        return os.path.exists(os.fspath(path))


__all__ = [
    "DEFAULT_RETRY_DELAYS",
    "EXPORT_ATOMIC_REPLACE_FAILED",
    "STORE_READ",
    "TomlGateway",
]
