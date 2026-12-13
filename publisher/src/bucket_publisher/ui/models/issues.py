"""Validation-issue rendering shared by the entries model, views and dialogs.

A :class:`~bucket_publisher.domain.models.ValidationIssue` carries a stable
``code``, a derived ``message_key`` and params -- never a translated sentence
(DOMAIN-MODEL section 9).  This module is the single UI-side place that turns
one issue into text:

    ``Translator.tr(issue.message_key, <English default>, **issue.params)``

so a locale pack only has to add the ``message_key`` rows; the inline default
keeps the dialog readable meanwhile.  A code is never hidden: when no default is
known the code itself is shown (the UI is allowed to show error codes, never
raw i18n key names).

Qt-free: takes any object exposing ``tr(key, default, **params)``.
"""

from __future__ import annotations

from ..format import EM_DASH

from typing import Iterable, Sequence

from ...domain.models import Severity, ValidationIssue
from ...domain.validation import make_issue, message_key_for


#: Inline English defaults, keyed by the stable code.  Locale packs win when the
#: corresponding ``message_key`` exists; this map only prevents an empty dialog.
DEFAULT_ISSUE_TEXTS: dict[str, str] = {
    # key (DOMAIN-MODEL section 4.1)
    "KEY_EMPTY": "A key is required.",
    "KEY_URL_SCHEME": "A key is an object name, not a URL.",
    "KEY_LEADING_SLASH": "A key must not start with '/'.",
    "KEY_BACKSLASH": "A key must use '/' separators.",
    "KEY_CONTROL_CHAR": "A key must not contain control characters.",
    "KEY_DOT_SEGMENT": "A key must not contain '.' or '..' segments.",
    "KEY_EMPTY_SEGMENT": "A key must not contain empty segments.",
    "KEY_PREFIX_ONLY": "A key must name an object, not a prefix.",
    "KEY_TOO_LONG": "Key is {bytes} bytes long (limit {limit}).",
    "KEY_EDGE_WHITESPACE": "A key should not start or end with whitespace.",
    "KEY_NOT_NFC": "A key should be Unicode NFC.",
    # dest (section 4.2-4.3)
    "DEST_DRIVE": "Destination must be a relative path.",
    "DEST_ABSOLUTE": "Destination must not be absolute.",
    "DEST_BACKSLASH": "Destination must use '/' separators.",
    "DEST_CONTROL_CHAR": "Destination must not contain control characters.",
    "DEST_ROOT_ESCAPE": "Destination escapes the run root.",
    "DEST_BAD_PERCENT_ESCAPE": "Destination has a malformed %XX escape.",
    "DEST_SEGMENT_TOO_LONG": "A destination segment is too long.",
    "DEST_TOO_LONG": "Destination is very long.",
    "DEST_EDGE_WHITESPACE": "Destination should not start or end with whitespace.",
    "DEST_CONFLICT_DUPLICATE": "Two enabled entries share this destination.",
    "DEST_CASE_COLLISION": "Another entry differs only by letter case.",
    # sha256 / sync (section 4.4)
    "SHA256_INVALID_FORMAT": "SHA-256 must be 64 hexadecimal characters.",
    "SHA256_NORMALIZED": "SHA-256 will be stored lowercase.",
    "SYNC_INVALID": "Sync must be a boolean.",
    # profiles (application-level identity codes)
    "PROFILE_REQUIRED": "Select a bucket profile first.",
    "PROFILE_NAME_INVALID": "Name is required (1-64 characters).",
    "PROFILE_ENDPOINT_INVALID": "Endpoint must be http(s)://host[:port] without a trailing '/'.",
    "PROFILE_BUCKET_INVALID": "Bucket is required and must not contain '/'.",
    "PROFILE_REGION_INVALID": "Region is required.",
    "PROFILE_PATH_STYLE_INVALID": "Path-style must be a boolean.",
    "PROFILE_IDENTITY_CONFLICT": "Another profile already uses this bucket identity.",
    # catalog / export / import
    "STORE_NOT_FOUND": "The record no longer exists.",
    "STORE_IO": "The catalog could not be read or written.",
    "STORE_CONFLICT": "A conflicting record already exists.",
    "STORE_BUSY": "The catalog is busy; try again.",
    "ENTRY_REVISION_CONFLICT": "The entry changed elsewhere; reload and retry.",
    "ENTRY_LOCAL_FILE_MISSING": "The local file of this enabled entry is missing.",
    "EXPORT_EMPTY": "Nothing to export yet.",
    "EXPORT_TARGET_NOT_WRITABLE": "The export target is not writable.",
    "EXPORT_ATOMIC_REPLACE_FAILED": "The sync map could not be replaced atomically.",
    "EXPORT_NEVER_UPLOADED": "This entry was never uploaded.",
    "IMPORT_SYNTAX_ERROR": "The sync map has a syntax error at line {line}, column {column}.",
    "IMPORT_MISSING_FILES": "The sync map has no [[files]] blocks.",
    "IMPORT_MISSING_KEY": "An imported entry is missing its key.",
    "IMPORT_UNKNOWN_FIELD": "An imported entry has an unknown field.",
    "IMPORT_LEGACY_FIELD": "An imported entry uses a legacy field.",
    "IMPORT_DUPLICATE_DEST": "Imported entries share a destination.",
    "IMPORT_ENTRY_SKIPPED": "An imported entry was skipped ({code}).",
    "IMPORT_DEST_NORMALIZED": "An explicit dest equals the default form.",
    "PROFILE_UNAVAILABLE": "No bucket profile is configured.",
    "TASK_CANCELLED": "The operation was cancelled.",
}


def default_issue_text(issue: ValidationIssue) -> str:
    """Readable fallback: known English default, else the stable code."""
    return DEFAULT_ISSUE_TEXTS.get(issue.code, issue.code or "ERROR")


def issue_key(issue: ValidationIssue) -> str:
    """The stable i18n key of one issue (never shown to the user)."""
    return issue.message_key or message_key_for(issue.code)


def issue_text(translator, issue: ValidationIssue) -> str:
    """Localized sentence for one issue (params substituted, key never shown)."""
    key = issue_key(issue)
    text = translator.tr(key, default_issue_text(issue), **dict(issue.params))
    return text


def issues_text(translator, issues: Iterable[ValidationIssue], *, limit: int = 0) -> str:
    """Join issue sentences with ``" · "``; ``limit > 0`` truncates to N items."""
    rendered: list[str] = []
    for index, issue in enumerate(issues):
        if limit > 0 and index >= limit:
            rendered.append("…")
            break
        rendered.append(issue_text(translator, issue))
    return " · ".join(rendered)


def has_errors(issues: Sequence[ValidationIssue]) -> bool:
    """True when at least one issue is an error (i.e. saving must be blocked)."""
    return any(issue.severity is Severity.ERROR for issue in issues)


def issues_from_exception(exc: BaseException) -> tuple[ValidationIssue, ...]:
    """Map any service failure onto ``ValidationIssue`` rows for the UI.

    ``ValidationFailure``/``ConflictError`` already carry ``issues``; any other
    domain error keeps its stable ``code`` so the view can still translate and
    the log keeps the diagnostic.
    """
    carried = getattr(exc, "issues", None)
    if carried:
        return tuple(carried)  # type: ignore[arg-type]
    code = str(getattr(exc, "code", "") or "ERROR_UNKNOWN")
    return (make_issue(code),)


__all__ = [
    "DEFAULT_ISSUE_TEXTS",
    "EM_DASH",
    "default_issue_text",
    "has_errors",
    "issue_key",
    "issue_text",
    "issues_from_exception",
    "issues_text",
]
