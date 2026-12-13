"""Stdlib logging setup for the publisher (plain text, never the database).

* The file handler is a :class:`~logging.handlers.RotatingFileHandler` writing
  UTF-8 ``data_dir/logs/publisher.log`` (5 MiB x 3 rotations, ARCHITECTURE
  section 9).  Log lines never enter SQLite: the catalog has no log/event table.
* A console handler is added only when explicitly requested (developer runs).
* Every handler formats through a redaction filter: ``Authorization`` /
  ``X-Amz-*`` header values, signed query strings and generic
  secret/token/password assignments become ``***`` before they reach disk.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import re
from pathlib import Path
from typing import Final

from ..packaging.paths import log_path as default_log_path

LOG_FORMAT: Final[str] = "%(asctime)s %(levelname)s %(name)s %(message)s"
DATE_FORMAT: Final[str] = "%Y-%m-%dT%H:%M:%S"
MAX_BYTES: Final[int] = 5 * 1024 * 1024
BACKUP_COUNT: Final[int] = 3
PLACEHOLDER: Final[str] = "***"

_AUTH_HEADER = re.compile(
    r"(?i)\b(authorization|proxy-authorization)\b\s*[:=]\s*[^\r\n]+"
)
_AWS_HEADER = re.compile(
    r"(?i)\b(x-amz-security-token|x-amz-signature|x-amz-credential|cookie|set-cookie)"
    r"\b\s*[:=]\s*[^\r\n&;]+"
)
_SIGNED_QUERY = re.compile(
    r"(?i)([?&](?:x-amz-signature|x-amz-credential|x-amz-security-token)=)[^&\s\"']+"
)
_GENERIC_SECRET = re.compile(
    r"(?i)\b((?:secret|password|passwd|token|access[_-]?key|session[_-]?token)"
    r"[A-Za-z0-9_.-]*)\s*[=:]\s*[^\s,;&\"']+"
)


def redact(value: str | bytes | None) -> str:
    """Return ``value`` with secrets removed; fixed placeholder ``***``.

    Idempotent and never raises: bytes are decoded as UTF-8 with replacement,
    ``None`` becomes ``""``.
    """
    if value is None:
        return ""
    if isinstance(value, bytes):
        text = value.decode("utf-8", "replace")
    elif isinstance(value, str):
        text = value
    else:  # pragma: no cover - defensive, callers pass str/bytes
        text = str(value)
    text = _AUTH_HEADER.sub(rf"\1: {PLACEHOLDER}", text)
    text = _AWS_HEADER.sub(rf"\1: {PLACEHOLDER}", text)
    text = _SIGNED_QUERY.sub(rf"\1{PLACEHOLDER}", text)
    text = _GENERIC_SECRET.sub(rf"\1={PLACEHOLDER}", text)
    return text


class RedactFilter(logging.Filter):
    """Logging filter applying :func:`redact` to the formatted message."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - malformed record
            return True
        cleaned = redact(message)
        if cleaned != message:
            record.msg = cleaned
            record.args = ()
        return True


def _level_value(level: str | int) -> int:
    if isinstance(level, int):
        return level
    return getattr(logging, str(level).upper(), logging.INFO)


def _build_file_handler(path: Path) -> logging.Handler:
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        path,
        maxBytes=MAX_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
        delay=False,
    )
    return handler


def configure(
    level: str | int = "INFO",
    log_path: str | os.PathLike[str] | None = None,
    console: bool = False,
) -> logging.Logger:
    """Install the publisher logging pipeline; return the root logger.

    Calling it again replaces the previously installed handlers instead of
    stacking them (no duplicated lines after a settings change).
    """
    numeric = _level_value(level)
    target = Path(log_path) if log_path is not None else default_log_path()
    formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)
    redaction = RedactFilter()

    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_bsp_managed", False):
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:  # pragma: no cover - defensive
                pass

    file_handler = _build_file_handler(target)
    file_handler.setLevel(numeric)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redaction)
    file_handler._bsp_managed = True  # type: ignore[attr-defined]
    root.addHandler(file_handler)

    if console:
        console_handler = logging.StreamHandler()
        console_handler.setLevel(numeric)
        console_handler.setFormatter(formatter)
        console_handler.addFilter(redaction)
        console_handler._bsp_managed = True  # type: ignore[attr-defined]
        console_handler._bsp_console = True  # type: ignore[attr-defined]
        root.addHandler(console_handler)

    root.setLevel(numeric)
    return root


def reset() -> None:
    """Remove publisher-installed handlers (tests / clean shutdown)."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_bsp_managed", False):
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:  # pragma: no cover - defensive
                pass


__all__ = [
    "BACKUP_COUNT",
    "DATE_FORMAT",
    "LOG_FORMAT",
    "MAX_BYTES",
    "PLACEHOLDER",
    "RedactFilter",
    "configure",
    "redact",
    "reset",
]
