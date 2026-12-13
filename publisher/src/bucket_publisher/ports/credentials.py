"""Credential resolution port (DOMAIN-MODEL section 8).

Credentials never enter the catalog, the TOML config files, the log or any
event payload. A handle exposes only the two/three keys the storage adapter
needs; the UI may show the source name and which keys are configured, never a
prefix or masked fragment.
"""

from __future__ import annotations

from typing import Protocol

from ..domain.models import BucketProfile


class CredentialHandle(Protocol):
    """Resolved secret material for one profile, valid for one operation."""

    @property
    def access_key(self) -> str: ...

    @property
    def secret_key(self) -> str: ...

    @property
    def session_token(self) -> str | None: ...

    @property
    def source(self) -> str:
        """``environment`` / ``.env`` / ``missing`` (display-only)."""
        ...


class CredentialSource(Protocol):
    def resolve(self, profile: BucketProfile) -> CredentialHandle:
        """Return a handle or raise ``CredentialError`` with missing keys."""
        ...

    def available_keys(self, profile: BucketProfile) -> tuple[str, ...]:
        """Configured key names only (for the "configured/missing" UI)."""
        ...
