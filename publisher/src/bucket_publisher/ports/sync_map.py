"""``SyncMapGateway`` port: byte I/O + atomic replace only.

Parsing and rendering live in exactly one place (the exporter codec); this
gateway never decides what a document means.
"""

from __future__ import annotations

from typing import Protocol


class SyncMapGateway(Protocol):
    def read_bytes(self, path: str) -> bytes:
        """Read the file as bytes; raise ``StorageError`` with ``STORE_READ``."""
        ...

    def write_atomic(self, path: str, data: bytes) -> None:
        """``mkstemp`` in the target directory -> fsync -> ``os.replace``.

        On Windows a held target retries at 100/300/700 ms; after the last
        failure the temp file is removed and ``EXPORT_ATOMIC_REPLACE_FAILED``
        is raised while the old file keeps its bytes.
        """
        ...

    def exists(self, path: str) -> bool: ...
