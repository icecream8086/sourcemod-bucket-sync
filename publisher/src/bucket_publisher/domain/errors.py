"""Domain error hierarchy (DOMAIN-MODEL section 9).

Errors carry a code plus parameters, never a translated sentence: the UI walks
``Translator.tr(message_key, default, **params)`` and stays language-agnostic.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .models import ValidationIssue


class DomainError(Exception):
    """Base class for every domain-level failure."""

    code: str = "ERROR_UNKNOWN"
    message_key: str = "error.unknown"

    def __init__(self, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message or self.code)
        if code is not None:
            self.code = code


class ValidationFailure(DomainError):
    """One or more field-level validation issues (all of them, never just the first)."""

    def __init__(self, issues: tuple[ValidationIssue, ...] = ()) -> None:
        super().__init__(f"{len(issues)} validation issue(s)")
        self.issues: tuple[ValidationIssue, ...] = tuple(issues)


class ConflictError(DomainError):
    """A state conflict, e.g. duplicate dest or an upload already in progress."""

    def __init__(self, message: str = "", *, code: str = "DEST_CONFLICT_DUPLICATE",
                 entry_ids: tuple[int, ...] = ()) -> None:
        super().__init__(message, code=code)
        self.entry_ids = entry_ids


class RevisionConflict(ConflictError):
    """Optimistic concurrency failure: the row changed since it was read."""

    def __init__(self, entry_id: int, expected: int, actual: int) -> None:
        super().__init__(
            f"entry {entry_id}: expected revision {expected}, found {actual}",
            code="ENTRY_REVISION_CONFLICT",
            entry_ids=(entry_id,),
        )
        self.expected = expected
        self.actual = actual


class StorageError(DomainError):
    """A file-system or catalog read/write failure."""

    def __init__(self, message: str = "", *, code: str = "STORE_IO",
                 path: str = "", cause: BaseException | None = None) -> None:
        super().__init__(message, code=code)
        self.path = path
        self.cause = cause


class CredentialError(DomainError):
    """Credentials are missing, incomplete or expired."""

    def __init__(self, message: str = "", *, code: str = "CRED_MISSING",
                 missing_keys: tuple[str, ...] = (), source: str = "missing") -> None:
        super().__init__(message, code=code)
        self.missing_keys = missing_keys
        self.source = source


class UnknownFailure(DomainError):
    """Anything not classified above. ``repr`` keeps the original for diagnostics."""

    def __init__(self, cause: BaseException | None = None) -> None:
        super().__init__(repr(cause) if cause is not None else "unknown failure",
                         code="ERROR_UNKNOWN")
        self.cause = cause


@dataclass(frozen=True, slots=True)
class ErrorInfo:
    """Serialisable shape of a classified error for events/log lines.

    It is never persisted: the catalog has no error-text column (DOMAIN-MODEL
    section 3/9). The only durable copies are ``JobFinished`` and the log file.
    """

    code: str
    message_key: str = ""
    params: dict[str, str | int] = field(default_factory=dict)
    detail: str | None = None
