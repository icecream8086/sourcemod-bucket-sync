"""Resolve bucket credentials from the environment or the bundled ``.env``.

Resolution order (DOMAIN-MODEL section 8, the first *complete* combination
wins; sources are never mixed):

1. process environment with ``BUCKET_ACCESS_KEY`` + ``BUCKET_SECRET_KEY``
   (``BUCKET_SESSION_TOKEN`` is optional) -> source ``environment``;
2. a ``.env`` beside the executable (project root for a source run) with the
   same pair -> source ``.env``;
3. nothing complete -> :class:`CredentialError` with ``missing_keys``.

There are deliberately no ``AWS_*`` aliases: the documented keys are the
``BUCKET_*`` ones and a second name would be a second source of truth.  A
credential value never appears in a message, an event, the log or the catalog;
only key names, the source category and the (non-secret) ``.env`` path are
exposed.  ``BUCKET_PUBLISHER_ENV_FILE`` overrides the path for tests/development
only and is never shown in the UI.

The ``.env`` file is parsed with ``python-dotenv`` for values, behind a
line-level prescan that reports invalid lines with line numbers while keeping
the valid keys (``dotenv_values`` would silently drop them).
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from dotenv import dotenv_values

from ...domain.errors import CredentialError
from ...ports.credentials import CredentialHandle
from ..packaging import paths

BUCKET_ACCESS_KEY = "BUCKET_ACCESS_KEY"
BUCKET_SECRET_KEY = "BUCKET_SECRET_KEY"
BUCKET_SESSION_TOKEN = "BUCKET_SESSION_TOKEN"
ENV_FILE_OVERRIDE = "BUCKET_PUBLISHER_ENV_FILE"

REQUIRED_KEYS = (BUCKET_ACCESS_KEY, BUCKET_SECRET_KEY)
OPTIONAL_KEYS = (BUCKET_SESSION_TOKEN,)
ALL_KEYS = REQUIRED_KEYS + OPTIONAL_KEYS

_LINE_RE = re.compile(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


@dataclass(frozen=True, slots=True)
class _Handle:
    """Immutable credential snapshot for exactly one operation."""

    access_key: str
    secret_key: str
    session_token: str | None
    source: str


class DotenvCredentialSource:
    """``CredentialSource`` implementation (environment -> ``.env`` -> missing)."""

    def __init__(
        self,
        *,
        env_path: Path | str | None = None,
        environ: Mapping[str, str] | None = None,
        log: Any | None = None,
    ) -> None:
        self._environ = dict(os.environ if environ is None else environ)
        self._log = log
        self._path = self._resolve_path(env_path)
        self._parsed: dict[str, str] | None = None
        self._invalid_lines: list[int] = []
        self._dotenv_error: str | None = None

    # -- paths ---------------------------------------------------------
    def _resolve_path(self, env_path: Path | str | None) -> Path | None:
        if env_path is not None:
            return Path(env_path)
        override = self._environ.get(ENV_FILE_OVERRIDE)
        if override:
            return Path(override)
        try:
            return Path(paths.env_path())
        except Exception:  # pragma: no cover - paths must not raise, defensive
            return None

    @property
    def path(self) -> Path | None:
        """The (non-secret) ``.env`` location for the settings UI."""
        return self._path

    # -- CredentialSource ---------------------------------------------
    def resolve(self, profile: object | None = None) -> CredentialHandle:
        """Return a handle or raise ``CredentialError`` naming missing keys."""
        env_access = self._nonempty(self._environ.get(BUCKET_ACCESS_KEY))
        env_secret = self._nonempty(self._environ.get(BUCKET_SECRET_KEY))
        if env_access and env_secret:
            return _Handle(
                access_key=env_access,
                secret_key=env_secret,
                session_token=self._nonempty(self._environ.get(BUCKET_SESSION_TOKEN)),
                source="environment",
            )
        dotenv = self._load_dotenv()
        dot_access = self._nonempty(dotenv.get(BUCKET_ACCESS_KEY))
        dot_secret = self._nonempty(dotenv.get(BUCKET_SECRET_KEY))
        if dot_access and dot_secret:
            return _Handle(
                access_key=dot_access,
                secret_key=dot_secret,
                session_token=self._nonempty(dotenv.get(BUCKET_SESSION_TOKEN)),
                source=".env",
            )
        available = self._available(self._environ) | set(self._available(dotenv))
        missing = tuple(key for key in REQUIRED_KEYS if key not in available)
        present = [key for key in REQUIRED_KEYS if key in available]
        if present:
            code = "CRED_PARTIAL"
            message = (
                "credentials are incomplete: missing " + ", ".join(missing)
                if missing
                else "credentials are incomplete: keys are split across sources"
            )
        else:
            code = "CRED_MISSING"
            message = "no credentials configured; missing " + ", ".join(missing)
        if self._dotenv_error is not None and dot_access is None and dot_secret is None:
            code = self._dotenv_error
            message = "credential file is not readable"
        raise CredentialError(
            message,
            code=code,
            missing_keys=missing,
            source="missing",
        )

    def available_keys(self, profile: object | None = None) -> tuple[str, ...]:
        """Configured key names only (never a prefix or masked value)."""
        available = self._available(self._environ) | set(
            self._available(self._load_dotenv())
        )
        return tuple(key for key in ALL_KEYS if key in available)

    # -- .env parsing --------------------------------------------------
    def _load_dotenv(self) -> dict[str, str]:
        if self._parsed is not None:
            return self._parsed
        values: dict[str, str] = {}
        path = self._path
        if path is None or not path.exists():
            self._parsed = values
            return values
        if path.is_dir():
            self._dotenv_error = "CRED_DOTENV_UNREADABLE"
            self._parsed = values
            return values
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            self._dotenv_error = "CRED_DOTENV_UNREADABLE"
            self._parsed = values
            return values
        literal: dict[str, str] = {}
        self._invalid_lines = []
        for line_number, raw_line in enumerate(text.splitlines(), start=1):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            match = _LINE_RE.match(line)
            if match is None:
                self._invalid_lines.append(line_number)
                continue
            key, value = match.group(1), match.group(2).strip()
            if "\x00" in value:
                self._invalid_lines.append(line_number)
                continue
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            literal[key] = value
        if self._invalid_lines:
            self._warn(
                "credential file contains invalid line(s): %s",
                ",".join(str(number) for number in self._invalid_lines),
            )
        try:
            parsed = dotenv_values(path, encoding="utf-8")
        except Exception:  # pragma: no cover - python-dotenv defensive
            parsed = {}
        for key in literal:
            value = parsed.get(key)
            if value is None:
                value = literal[key]
            if "\x00" in value:
                continue
            values[key] = value
        self._check_permissions(path)
        self._parsed = values
        return values

    def _check_permissions(self, path: Path) -> None:
        try:
            mode = path.stat().st_mode
        except OSError:  # pragma: no cover - race
            return
        if os.name != "nt" and mode & (stat.S_IRWXG | stat.S_IRWXO):
            self._warn(
                "credential file is readable by other users: %s",
                path.name,
            )

    def _warn(self, message: str, *args: object) -> None:
        if self._log is None:
            return
        try:
            self._log.warning(message, *args)
        except Exception:  # pragma: no cover
            pass

    @staticmethod
    def _nonempty(value: str | None) -> str | None:
        if value is None:
            return None
        return value if value != "" else None

    @staticmethod
    def _available(values: Mapping[str, str]) -> set[str]:
        return {key for key, value in values.items() if value not in (None, "")}


__all__ = [
    "BUCKET_ACCESS_KEY",
    "BUCKET_SECRET_KEY",
    "BUCKET_SESSION_TOKEN",
    "DotenvCredentialSource",
    "ENV_FILE_OVERRIDE",
    "REQUIRED_KEYS",
]
