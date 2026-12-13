"""Pure field validation (DOMAIN-MODEL sections 4.1, 4.4, 4.5, 4.7).

Every finding is a :class:`ValidationIssue` carrying a stable ``code``, a
derived ``message_key`` and numeric/string params -- never a translated
sentence and never file content or an absolute local path.

Public entry points:

* :func:`validate_entry` -- ``key``/``dest``/``sync``/``sha256`` for one entry;
* :func:`validate_key` / :func:`validate_dest` / :func:`validate_sha256` /
  :func:`validate_sync` -- one field at a time (same codes);
* :func:`validate_map_entry` -- convenience wrapper over ``MapEntry``;
* :func:`validate_publish_prerequisites` -- the publish/export gate for
  ``ENTRY_LOCAL_FILE_MISSING`` (purity means the caller decides whether the
  local file still exists);
* :func:`find_dest_conflicts` -- §4.5 duplicate/case-collision scan over a
  workspace (same profile, ``sync = true`` only).

Key rules deliberately reject ``.``/``..`` segments instead of normalizing
them: a raw key is an opaque S3 name and §4.1 explains why CDN URL
normalization makes that unsafe.  ``dest`` is a local path, so it *is*
normalized (see :mod:`bucket_publisher.domain.dest`).

Pure Python only; no os/pathlib/TOML/Qt imports.
"""

from __future__ import annotations

import unicodedata
from typing import Iterable, Mapping

from .dest import (
    message_key_for_dest,
    resolve_dest,
)
from .models import MapEntry, Severity, ValidationIssue

KEY_BYTES_LIMIT = 1024
SHA256_HEX_LENGTH = 64
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_CONTROL_LIMIT = 0x1F
_CONTROL_DEL = 0x7F

# DOMAIN-MODEL §4.7: code -> default severity.  ``severity`` is only a default
# (a caller/configuration may upgrade it), and it is what ``make_issue`` uses
# when a finding does not override it.
ISSUE_SEVERITIES: Mapping[str, Severity] = {
    # key
    "KEY_EMPTY": Severity.ERROR,
    "KEY_URL_SCHEME": Severity.ERROR,
    "KEY_LEADING_SLASH": Severity.ERROR,
    "KEY_BACKSLASH": Severity.ERROR,
    "KEY_CONTROL_CHAR": Severity.ERROR,
    "KEY_DOT_SEGMENT": Severity.ERROR,
    "KEY_EMPTY_SEGMENT": Severity.ERROR,
    "KEY_PREFIX_ONLY": Severity.ERROR,
    "KEY_TOO_LONG": Severity.ERROR,
    "KEY_EDGE_WHITESPACE": Severity.WARNING,
    "KEY_NOT_NFC": Severity.WARNING,
    # dest
    "DEST_DRIVE": Severity.ERROR,
    "DEST_ABSOLUTE": Severity.ERROR,
    "DEST_BACKSLASH": Severity.ERROR,
    "DEST_CONTROL_CHAR": Severity.ERROR,
    "DEST_ROOT_ESCAPE": Severity.ERROR,
    "DEST_BAD_PERCENT_ESCAPE": Severity.ERROR,
    "DEST_SEGMENT_TOO_LONG": Severity.ERROR,
    "DEST_TOO_LONG": Severity.WARNING,
    "DEST_EDGE_WHITESPACE": Severity.WARNING,
    # sha256 / sync
    "SHA256_INVALID_FORMAT": Severity.ERROR,
    "SHA256_NORMALIZED": Severity.WARNING,
    "SYNC_INVALID": Severity.ERROR,
    # conflicts / export gate
    "DEST_CONFLICT_DUPLICATE": Severity.ERROR,
    "DEST_CASE_COLLISION": Severity.WARNING,
    "EXPORT_EMPTY": Severity.ERROR,
    "EXPORT_TARGET_NOT_WRITABLE": Severity.ERROR,
    "EXPORT_ATOMIC_REPLACE_FAILED": Severity.ERROR,
    "EXPORT_NEVER_UPLOADED": Severity.WARNING,
    "ENTRY_NOT_UPLOADED": Severity.INFO,
    "ENTRY_LOCAL_FILE_MISSING": Severity.ERROR,
    "ENTRY_LOCAL_FILE_CHANGED": Severity.INFO,
    # part planning
    "PART_SIZE_OUT_OF_RANGE": Severity.ERROR,
    "UPLOAD_PART_COUNT_OVERFLOW": Severity.ERROR,
    # upload failures (events/logs only)
    "UPLOAD_EMPTY_FILE": Severity.ERROR,
    "UPLOAD_IN_PROGRESS": Severity.ERROR,
    "UPLOAD_NO_SUCH_UPLOAD": Severity.WARNING,
    "UPLOAD_PART_RETRY_EXHAUSTED": Severity.ERROR,
    "UPLOAD_CHECKSUM_MISMATCH": Severity.ERROR,
    # import
    "IMPORT_SYNTAX_ERROR": Severity.ERROR,
    "IMPORT_MISSING_FILES": Severity.ERROR,
    "IMPORT_MISSING_KEY": Severity.ERROR,
    "IMPORT_UNKNOWN_FIELD": Severity.WARNING,
    "IMPORT_LEGACY_FIELD": Severity.INFO,
    "IMPORT_DUPLICATE_DEST": Severity.WARNING,
    "IMPORT_ENTRY_SKIPPED": Severity.WARNING,
    # credentials / store
    "CRED_MISSING": Severity.ERROR,
    "CRED_PARTIAL": Severity.ERROR,
    "CRED_INVALID_DOTENV_LINE": Severity.WARNING,
    "CRED_DOTENV_UNREADABLE": Severity.ERROR,
    "CRED_SESSION_EXPIRED": Severity.ERROR,
    "STORE_CORRUPT": Severity.ERROR,
    "STORE_BUSY": Severity.ERROR,
    "STORE_SCHEMA_TOO_NEW": Severity.ERROR,
    "STORE_WAL_UNAVAILABLE": Severity.WARNING,
    # Internal guards that are not persisted or shown as user input errors:
    # an illegal state transition is a programming error, and the S3 object
    # size ceiling has no §4.7 row although §3 requires the rejection.
    "ENTRY_INVALID_TRANSITION": Severity.ERROR,
    "UPLOAD_ENTITY_TOO_LARGE": Severity.ERROR,
}

_MESSAGE_KEY_NAMESPACES: tuple[tuple[str, str], ...] = (
    ("SHA256_", "validation.sha256."),
    ("SYNC_", "validation.sync."),
    ("PART_SIZE_", "validation.part_size."),
    ("ENTRY_", "validation.entry."),
    ("IMPORT_", "validation.import."),
    ("EXPORT_", "validation.export."),
    ("CRED_", "credential."),
    ("UPLOAD_", "upload.err."),
    ("STORE_", "store."),
)


def message_key_for(code: str) -> str:
    """Derive the stable i18n key for an issue ``code`` (DOMAIN-MODEL §4.7).

    ``KEY_*``/``DEST_*``/``SHA256_*`` map mechanically; the three documented
    namespace exceptions (``CRED_*``, ``UPLOAD_*``, ``STORE_*``/``EXPORT_*``)
    are hard-coded.  ``message_key`` never contains user input.
    """
    if code.startswith("KEY_"):
        return "validation.key." + code[len("KEY_") :].lower()
    if code.startswith("DEST_"):
        return message_key_for_dest(code)
    for prefix, namespace in _MESSAGE_KEY_NAMESPACES:
        if code.startswith(prefix):
            return namespace + code[len(prefix) :].lower()
    return "validation." + code.lower()


def severity_of(code: str) -> Severity:
    """Default severity for ``code`` (unknown codes default to ``error``)."""
    return ISSUE_SEVERITIES.get(code, Severity.ERROR)


def make_issue(
    code: str,
    *,
    severity: Severity | None = None,
    field: str | None = None,
    params: Mapping[str, str | int] | None = None,
) -> ValidationIssue:
    """Build one issue with the derived ``message_key`` and default severity."""
    return ValidationIssue(
        code=code,
        severity=severity if severity is not None else severity_of(code),
        field=field,
        message_key=message_key_for(code),
        params=dict(params or {}),
    )


def _has_error(issues: Iterable[ValidationIssue]) -> bool:
    return any(issue.severity is Severity.ERROR for issue in issues)


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8", "surrogatepass"))


def _first_control(key: str) -> int | None:
    for char in key:
        codepoint = ord(char)
        if codepoint <= _CONTROL_LIMIT or codepoint == _CONTROL_DEL:
            return codepoint
    return None


def validate_key(key: str) -> tuple[ValidationIssue, ...]:
    """All ``KEY_*`` rules from DOMAIN-MODEL §4.1 (errors and warnings)."""
    if not isinstance(key, str):
        raise TypeError(f"key must be str, got {type(key).__name__}")
    if key.strip() == "":
        return (make_issue("KEY_EMPTY", field="key"),)
    issues: list[ValidationIssue] = []
    size = _utf8_len(key)
    if size > KEY_BYTES_LIMIT:
        issues.append(
            make_issue(
                "KEY_TOO_LONG",
                field="key",
                params={"bytes": size, "limit": KEY_BYTES_LIMIT},
            )
        )
    if "://" in key:
        issues.append(
            make_issue(
                "KEY_URL_SCHEME",
                field="key",
                params={"scheme": key.split("://", 1)[0]},
            )
        )
    if key.startswith("/"):
        issues.append(make_issue("KEY_LEADING_SLASH", field="key"))
    backslash = key.find("\\")
    if backslash >= 0:
        issues.append(
            make_issue("KEY_BACKSLASH", field="key", params={"index": backslash})
        )
    control = _first_control(key)
    if control is not None:
        issues.append(
            make_issue("KEY_CONTROL_CHAR", field="key", params={"codepoint": control})
        )
    segments = key.split("/")
    for index, segment in enumerate(segments, start=1):
        if segment in (".", ".."):
            issues.append(
                make_issue(
                    "KEY_DOT_SEGMENT",
                    field="key",
                    params={"segment": segment, "index": index},
                )
            )
    if key.endswith("/"):
        issues.append(make_issue("KEY_PREFIX_ONLY", field="key"))
    last_index = len(segments)
    for index, segment in enumerate(segments, start=1):
        if segment != "":
            continue
        if index == 1 and key.startswith("/"):
            continue
        if index == last_index and key.endswith("/"):
            continue
        issues.append(
            make_issue("KEY_EMPTY_SEGMENT", field="key", params={"index": index})
        )
    if key != key.strip():
        issues.append(make_issue("KEY_EDGE_WHITESPACE", field="key"))
    if unicodedata.normalize("NFC", key) != key:
        issues.append(
            make_issue(
                "KEY_NOT_NFC",
                field="key",
                params={"bytes_nfc": _utf8_len(unicodedata.normalize("NFC", key))},
            )
        )
    return tuple(issues)


def validate_dest(
    dest: str | None,
    key: str,
    *,
    filename_encoding: str = "url",
) -> tuple[ValidationIssue, ...]:
    """All ``DEST_*`` rules (§4.2/§4.3); ``dest`` may be omitted (``None``/blank)."""
    _, issues = resolve_dest(
        dest, key, filename_encoding=filename_encoding
    )
    return issues


def normalize_sha256(value: str | None) -> str | None:
    """Return the lowercase value when it is exactly 64 hex chars, else ``None``."""
    if value is None or value == "":
        return None
    if len(value) != SHA256_HEX_LENGTH:
        return None
    if any(char not in _HEX_DIGITS for char in value):
        return None
    return value.lower()


def validate_sha256(sha256: str | None) -> tuple[ValidationIssue, ...]:
    """§4.4: blank is allowed; uppercase is normalized (warning); else 64 hex."""
    if sha256 is None or sha256 == "":
        return ()
    lowered = normalize_sha256(sha256)
    if lowered is None:
        return (
            make_issue(
                "SHA256_INVALID_FORMAT",
                field="sha256",
                params={"length": len(sha256)},
            ),
        )
    if lowered != sha256:
        return (make_issue("SHA256_NORMALIZED", field="sha256"),)
    return ()


def validate_sync(sync: bool) -> tuple[ValidationIssue, ...]:
    """``sync`` is a real boolean; no lenient 0/1/"false" coercion."""
    if type(sync) is not bool:
        return (
            make_issue(
                "SYNC_INVALID",
                field="sync",
                params={"value": repr(sync)},
            ),
        )
    return ()


def validate_entry(
    key: str,
    dest: str | None = None,
    sync: bool = True,
    sha256: str | None = None,
    *,
    filename_encoding: str = "url",
) -> tuple[ValidationIssue, ...]:
    """Validate one entry's fields (§4.1/§4.2/§4.4) and return *all* issues."""
    issues: list[ValidationIssue] = []
    issues.extend(validate_key(key))
    key_empty = key.strip() == ""
    dest_blank = dest is None or dest.strip() == ""
    # An empty key cannot have a derivable default dest; reporting the missing
    # key is enough (the user has to fix the key anyway).
    if not (key_empty and dest_blank):
        issues.extend(validate_dest(dest, key, filename_encoding=filename_encoding))
    issues.extend(validate_sha256(sha256))
    issues.extend(validate_sync(sync))
    return tuple(issues)


def validate_map_entry(
    entry: MapEntry,
    *,
    filename_encoding: str = "url",
) -> tuple[ValidationIssue, ...]:
    """``validate_entry`` over the four user-editable fields of a ``MapEntry``."""
    return validate_entry(
        entry.key,
        entry.dest,
        entry.sync,
        entry.sha256,
        filename_encoding=filename_encoding,
    )


def validate_publish_prerequisites(
    entry: MapEntry,
    *,
    local_path_exists: bool = True,
) -> tuple[ValidationIssue, ...]:
    """§4.6 publish gate: an enabled entry must have a readable local file.

    Only ``sync = true`` entries are gated; disabled entries are exported as
    ``sync = false`` without touching their source file.  ``local_path_exists``
    is supplied by the caller because domain code cannot stat the filesystem.
    """
    if not entry.sync:
        return ()
    if entry.local_path is not None and entry.local_path != "" and local_path_exists:
        return ()
    params: dict[str, str | int] = {"key": entry.key}
    if entry.local_path:
        params["basename"] = entry.local_path.replace("\\", "/").rsplit("/", 1)[-1]
    return (
        make_issue("ENTRY_LOCAL_FILE_MISSING", field="local_path", params=params),
    )


def _entry_identity(entry: MapEntry, position: int) -> int:
    return entry.id if entry.id is not None else position


def find_dest_conflicts(
    entries: Iterable[MapEntry],
    *,
    filename_encoding: str = "url",
) -> tuple[ValidationIssue, ...]:
    """§4.5 duplicate ``effective_dest`` scan for one profile.

    Byte-equal destinations of two enabled entries are
    ``DEST_CONFLICT_DUPLICATE`` (error, blocks export and publish).  Values that
    differ only by case are ``DEST_CASE_COLLISION`` (warning, does not block):
    the server is case-sensitive Linux, but the Windows client cannot tell them
    apart.  Disabled entries do not participate.  Each side of a pair gets its
    own issue so the UI can mark both rows.
    """
    resolved: list[tuple[int, MapEntry, str]] = []
    for position, entry in enumerate(entries, start=1):
        value, issues = resolve_dest(
            entry.dest, entry.key, filename_encoding=filename_encoding
        )
        if not value or _has_error(issues):
            continue
        if not entry.sync:
            continue
        resolved.append((position, entry, value))
    issues_out: list[ValidationIssue] = []
    for left in range(len(resolved)):
        left_position, left_entry, left_dest = resolved[left]
        for right in range(left + 1, len(resolved)):
            right_position, right_entry, right_dest = resolved[right]
            if left_entry.profile_id != right_entry.profile_id:
                continue
            left_id = _entry_identity(left_entry, left_position)
            right_id = _entry_identity(right_entry, right_position)
            if left_dest == right_dest:
                issues_out.append(
                    make_issue(
                        "DEST_CONFLICT_DUPLICATE",
                        field="dest.conflict",
                        params={"other_entry_id": right_id, "dest": left_dest},
                    )
                )
                issues_out.append(
                    make_issue(
                        "DEST_CONFLICT_DUPLICATE",
                        field="dest.conflict",
                        params={"other_entry_id": left_id, "dest": right_dest},
                    )
                )
            elif left_dest.lower() == right_dest.lower():
                issues_out.append(
                    make_issue(
                        "DEST_CASE_COLLISION",
                        field="dest",
                        params={"other_entry_id": right_id, "dest": left_dest},
                    )
                )
                issues_out.append(
                    make_issue(
                        "DEST_CASE_COLLISION",
                        field="dest",
                        params={"other_entry_id": left_id, "dest": right_dest},
                    )
                )
    return tuple(issues_out)


def entries_with_errors(
    issues: Iterable[ValidationIssue],
) -> bool:
    """True when ``issues`` contains at least one error (blocking) finding."""
    return _has_error(issues)


__all__ = [
    "ISSUE_SEVERITIES",
    "KEY_BYTES_LIMIT",
    "SHA256_HEX_LENGTH",
    "entries_with_errors",
    "find_dest_conflicts",
    "make_issue",
    "message_key_for",
    "normalize_sha256",
    "severity_of",
    "validate_dest",
    "validate_entry",
    "validate_key",
    "validate_map_entry",
    "validate_publish_prerequisites",
    "validate_sha256",
    "validate_sync",
]
