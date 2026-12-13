"""Destination derivation and normalization (DOMAIN-MODEL sections 4.2-4.3).

``dest`` is a POSIX relative path under the srcds run root.  This module is the
single place that turns the user's raw text (or the omitted-``dest`` formula)
into the *effective* destination:

* ``default_dest(key)``     -- the omitted-``dest`` formula, ``left4dead2/addons/<key basename>``;
* ``normalize_dest(raw)``   -- §4.2 steps 1-5 for an explicit ``dest``;
* ``resolve_dest(raw,key)`` -- both of the above plus the directory form;
* ``effective_dest(entry)`` -- convenience wrapper over a ``MapEntry``.

Rules implemented verbatim from DOMAIN-MODEL §4.2/§4.3:

* in ``url`` mode the whole string is percent-decoded **once**, then the
  decoded value is re-validated from step 2 (a decoded ``/`` or ``..`` cannot
  bypass the escape check);
* ``/`` splits segments, empty segments and ``.`` are dropped;
* ``..`` pops the stack, and popping an empty stack is ``DEST_ROOT_ESCAPE``;
* a trailing ``/`` (directory semantics) appends the key basename;
* drive letters, leading ``/``, ``\\``, control characters (0x00-0x1F, 0x7F),
  segment length (255 bytes) and total length (1024 bytes, warning) are checked
  on the final value;
* invalid ``%XX`` escapes are ``DEST_BAD_PERCENT_ESCAPE``.

Pure Python only: no os/pathlib, no I/O, stdlib ``re`` plus ``domain.models``.
The functions return ``(value, issues)`` and never raise for user input; a
non-empty value is only returned when no issue with ``Severity.ERROR`` exists.
"""

from __future__ import annotations

import re
from typing import Iterable

from .models import MapEntry, Severity, ValidationIssue

DEFAULT_DEST_PREFIX = "left4dead2/addons/"
DEST_SEGMENT_BYTES_LIMIT = 255
DEST_TOTAL_BYTES_LIMIT = 1024
FILENAME_ENCODINGS = ("url", "raw")

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

_ERROR_CODES = frozenset(
    {
        "DEST_DRIVE",
        "DEST_ABSOLUTE",
        "DEST_BACKSLASH",
        "DEST_CONTROL_CHAR",
        "DEST_ROOT_ESCAPE",
        "DEST_BAD_PERCENT_ESCAPE",
        "DEST_SEGMENT_TOO_LONG",
        "DEST_CONFLICT_DUPLICATE",
    }
)
_WARNING_CODES = frozenset(
    {"DEST_TOO_LONG", "DEST_EDGE_WHITESPACE", "DEST_CASE_COLLISION"}
)


def message_key_for_dest(code: str) -> str:
    """Mechanical ``DEST_*`` -> ``validation.dest.*`` mapping (DOMAIN-MODEL §4.7)."""
    if code.startswith("DEST_"):
        return "validation.dest." + code[len("DEST_") :].lower()
    return "validation.dest." + code.lower()


def _severity(code: str) -> Severity:
    if code in _ERROR_CODES:
        return Severity.ERROR
    if code in _WARNING_CODES:
        return Severity.WARNING
    return Severity.ERROR


def dest_issue(
    code: str,
    *,
    severity: Severity | None = None,
    field: str | None = "dest",
    params: dict[str, str | int] | None = None,
) -> ValidationIssue:
    """Build a ``ValidationIssue`` in the ``DEST_*`` namespace."""
    return ValidationIssue(
        code=code,
        severity=severity if severity is not None else _severity(code),
        field=field,
        message_key=message_key_for_dest(code),
        params=dict(params or {}),
    )


def _has_error(issues: Iterable[ValidationIssue]) -> bool:
    return any(issue.severity is Severity.ERROR for issue in issues)


def _dedupe(issues: Iterable[ValidationIssue]) -> tuple[ValidationIssue, ...]:
    """Drop exact duplicates while keeping first-seen order (deterministic)."""
    seen: set[tuple[object, ...]] = set()
    result: list[ValidationIssue] = []
    for issue in issues:
        key = (
            issue.code,
            issue.severity,
            tuple(sorted((str(k), str(v)) for k, v in issue.params.items())),
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(issue)
    return tuple(result)


def _utf8_len(text: str) -> int:
    # ``surrogatepass`` keeps arbitrary Python strings measurable (property
    # tests generate lone surrogates); a plain encode() would raise.
    return len(text.encode("utf-8", "surrogatepass"))


def key_basename(key: str) -> str:
    """The part after the last ``/`` (keys cannot end with ``/`` once valid)."""
    return key.rsplit("/", 1)[-1]


def default_dest(key: str) -> str:
    """The omitted-``dest`` formula: ``left4dead2/addons/<key basename>``."""
    return DEFAULT_DEST_PREFIX + key_basename(key)


def _percent_decode(text: str) -> tuple[str, tuple[ValidationIssue, ...]]:
    """Decode ``%XX`` once; invalid escapes are reported, not silently kept."""
    out = bytearray()
    issues: list[ValidationIssue] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "%":
            pair = text[index + 1 : index + 3]
            if len(pair) == 2 and pair[0] in _HEX_DIGITS and pair[1] in _HEX_DIGITS:
                out.append(int(pair, 16))
                index += 3
                continue
            issues.append(
                dest_issue(
                    "DEST_BAD_PERCENT_ESCAPE",
                    params={"escape": text[index : index + 3] or "%"},
                )
            )
            index += 1
            continue
        out.extend(char.encode("utf-8", "surrogatepass"))
        index += 1
    try:
        return out.decode("utf-8", "surrogatepass"), tuple(issues)
    except UnicodeDecodeError:
        issues.append(
            dest_issue("DEST_BAD_PERCENT_ESCAPE", params={"escape": text})
        )
        return text, tuple(issues)


def _surface_issues(text: str) -> list[ValidationIssue]:
    """Checks that apply to the whole string before segment normalization."""
    issues: list[ValidationIssue] = []
    if _DRIVE_RE.match(text):
        issues.append(dest_issue("DEST_DRIVE", params={"drive": text[:2]}))
    if text.startswith("/"):
        issues.append(dest_issue("DEST_ABSOLUTE"))
    backslash = text.find("\\")
    if backslash >= 0:
        issues.append(dest_issue("DEST_BACKSLASH", params={"index": backslash}))
    for char in text:
        codepoint = ord(char)
        if codepoint <= 0x1F or codepoint == 0x7F:
            issues.append(
                dest_issue("DEST_CONTROL_CHAR", params={"codepoint": codepoint})
            )
            break
    return issues


def _collapse_segments(text: str) -> tuple[str, list[ValidationIssue]]:
    """§4.2 steps 2-3: drop empty/``.`` segments, resolve ``..`` with a stack."""
    stack: list[str] = []
    issues: list[ValidationIssue] = []
    for index, segment in enumerate(text.split("/"), start=1):
        if segment == "" or segment == ".":
            continue
        if segment == "..":
            if not stack:
                issues.append(
                    dest_issue("DEST_ROOT_ESCAPE", params={"index": index})
                )
                return "", issues
            stack.pop()
            continue
        stack.append(segment)
    return "/".join(stack), issues


def _length_issues(value: str) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    segments = [segment for segment in value.split("/") if segment]
    for index, segment in enumerate(segments, start=1):
        size = _utf8_len(segment)
        if size > DEST_SEGMENT_BYTES_LIMIT:
            issues.append(
                dest_issue(
                    "DEST_SEGMENT_TOO_LONG",
                    params={
                        "bytes": size,
                        "limit": DEST_SEGMENT_BYTES_LIMIT,
                        "index": index,
                    },
                )
            )
    total = _utf8_len(value)
    if total > DEST_TOTAL_BYTES_LIMIT:
        issues.append(
            dest_issue(
                "DEST_TOO_LONG",
                params={"bytes": total, "limit": DEST_TOTAL_BYTES_LIMIT},
            )
        )
    return issues


def _final_issues(value: str) -> list[ValidationIssue]:
    """§4.2 step 5: the final effective value must still be a plain relative path."""
    issues: list[ValidationIssue] = []
    if value == "":
        issues.append(dest_issue("DEST_ROOT_ESCAPE", params={"index": 1}))
    if value.startswith("/"):
        issues.append(dest_issue("DEST_ABSOLUTE"))
    for index, segment in enumerate(value.split("/"), start=1):
        if segment == "..":
            issues.append(dest_issue("DEST_ROOT_ESCAPE", params={"index": index}))
    issues.extend(_length_issues(value))
    return issues


def normalize_dest(
    raw: str | None,
    *,
    filename_encoding: str = "url",
) -> tuple[str, tuple[ValidationIssue, ...]]:
    """Normalize one explicit ``dest`` value (DOMAIN-MODEL §4.2).

    Returns ``(normalized, issues)``.  ``normalized`` keeps a trailing ``/`` to
    signal the directory form and is ``""`` whenever an error was found (or for
    blank input, which means "omitted" -- use :func:`resolve_dest` for that).
    """
    if filename_encoding not in FILENAME_ENCODINGS:
        raise ValueError(
            f"filename_encoding must be one of {FILENAME_ENCODINGS!r}, "
            f"got {filename_encoding!r}"
        )
    if raw is None:
        return "", ()
    text = raw
    if text.strip() == "":
        return "", ()
    issues: list[ValidationIssue] = []
    if text != text.strip():
        issues.append(dest_issue("DEST_EDGE_WHITESPACE", severity=Severity.WARNING))
        text = text.strip()
    if filename_encoding == "url":
        decoded, decode_issues = _percent_decode(text)
        issues.extend(decode_issues)
        if decode_issues:
            return "", _dedupe(issues)
        text = decoded
    surface = _surface_issues(text)
    issues.extend(surface)
    if surface:
        return "", _dedupe(issues)
    collapsed, collapse_issues = _collapse_segments(text)
    issues.extend(collapse_issues)
    if collapse_issues or collapsed == "":
        if collapsed == "" and not collapse_issues:
            issues.append(dest_issue("DEST_ROOT_ESCAPE", params={"index": 1}))
        return "", _dedupe(issues)
    normalized = collapsed + "/" if text.endswith("/") else collapsed
    issues.extend(_length_issues(normalized))
    issues = list(_dedupe(issues))
    if _has_error(issues):
        return "", tuple(issues)
    return normalized, tuple(issues)


def _append_basename(
    normalized: str, key: str
) -> tuple[str, tuple[ValidationIssue, ...]]:
    basename = key_basename(key)
    if basename in ("", ".", ".."):
        return "", (
            dest_issue("DEST_ROOT_ESCAPE", params={"index": 1}),
        )
    return normalized + basename, ()


def resolve_dest(
    raw: str | None,
    key: str,
    *,
    filename_encoding: str = "url",
) -> tuple[str, tuple[ValidationIssue, ...]]:
    """Resolve a stored ``dest`` (``None``/blank = omitted) to the effective path.

    The omitted form applies :func:`default_dest` and then still validates the
    formula result (§4.3: e.g. a ``%20`` in the key basename is decoded).
    """
    if raw is None or raw.strip() == "":
        if key_basename(key) in ("", ".", ".."):
            return "", (dest_issue("DEST_ROOT_ESCAPE", params={"index": 1}),)
        candidate, issues = normalize_dest(
            default_dest(key), filename_encoding=filename_encoding
        )
    else:
        candidate, issues = normalize_dest(
            raw, filename_encoding=filename_encoding
        )
    if not candidate or _has_error(issues):
        return "", issues
    if candidate.endswith("/"):
        candidate, append_issues = _append_basename(candidate, key)
        if not candidate:
            return "", _dedupe(issues + append_issues)
        issues = issues + append_issues
    issues = _dedupe(issues + tuple(_final_issues(candidate)))
    if _has_error(issues):
        return "", issues
    return candidate, issues


def effective_dest(
    entry: MapEntry,
    *,
    filename_encoding: str = "url",
) -> tuple[str, tuple[ValidationIssue, ...]]:
    """Effective destination for one ``MapEntry`` (derived, never stored)."""
    return resolve_dest(
        entry.dest, entry.key, filename_encoding=filename_encoding
    )


def default_effective_dest(
    key: str,
    *,
    filename_encoding: str = "url",
) -> tuple[str, tuple[ValidationIssue, ...]]:
    """The effective value of the omitted-``dest`` form for ``key``."""
    return resolve_dest(None, key, filename_encoding=filename_encoding)


def is_rename(effective: str, key: str) -> bool:
    """True when the effective basename differs from the key basename (§4.2)."""
    return key_basename(effective) != key_basename(key)


def is_default_dest(
    effective: str,
    key: str,
    *,
    filename_encoding: str = "url",
) -> bool:
    """True when ``effective`` is semantically equal to the omitted form."""
    default, issues = default_effective_dest(
        key, filename_encoding=filename_encoding
    )
    return bool(default) and not _has_error(issues) and default == effective
