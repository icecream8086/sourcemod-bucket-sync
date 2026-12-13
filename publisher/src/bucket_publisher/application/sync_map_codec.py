"""Canonical ``sync_map.toml`` codec (DOMAIN-MODEL section 5).

This is the *only* place that knows the textual shape of ``sync_map.toml``.
It is pure: no file I/O, no ``tomllib``/``tomlkit``, no ``os``/``pathlib``.
Atomic writes live in ``infrastructure/sync_map/toml_gateway.py`` and the
export/import use cases orchestrate them.

Canonical write form (DOMAIN-MODEL §5.1, sample in §5.4)::

    # sync_map.toml —— 由 bucket_publisher 生成（...）
    # 根目录 = srcds 运行根目录（srcds_linux 所在目录）；dest 相对它。
    [[files]]
    key = "maps/c1m1_hotel.vpk"
    sha256 = "..."

Field order is always ``key`` -> ``dest`` -> ``sync`` -> ``sha256``; blocks are
separated by one blank line; line endings are LF; UTF-8 with non-ASCII written
directly; ``"``/``\\\\``/control characters are escaped as TOML basic strings.
Omissions are semantic, not lossy: ``dest`` is written only when it differs
from the ``left4dead2/addons/<basename>`` formula, ``sync`` only when false,
``sha256`` only when non-empty.

Read form (§5.2): a deliberately small, line-oriented TOML subset -- top-level
``[[files]]`` tables with the four scalar fields.  Multi-line strings/arrays
inside an ignored table are not supported (the contract only ever writes the
four single-line fields); anything else that is malformed raises
:class:`SyncMapSyntaxError` with 1-based ``line``/``column`` so the caller can
report ``IMPORT_SYNTAX_ERROR`` and apply nothing (all-or-nothing).  Semantic
problems (missing key, wrong type, invalid key/dest/sha256, unknown fields) are
returned as per-entry ``ValidationIssue`` values instead of raising.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

from ..constants import APP_VERSION
from ..domain.dest import default_effective_dest, resolve_dest
from ..domain.errors import DomainError, ValidationFailure
from ..domain.models import MapEntry, Severity, ValidationIssue
from ..domain.validation import (
    make_issue,
    normalize_sha256,
    validate_entry,
)

ALLOWED_FIELDS: tuple[str, ...] = ("key", "dest", "sync", "sha256")

# DOMAIN-MODEL §11: historical field names are remapped, not guessed.  The map
# starts empty (the documented initial value) and can grow without touching the
# parser.
LEGACY_FIELD_MAP: dict[str, str] = {}

# Marker used in ``IMPORT_ENTRY_SKIPPED.params["code"]`` when the TOML value has
# the wrong type for a known field (§11: "error, skip the entry, report
# index/line").  It is a params value, not a ValidationIssue.code.
TYPE_MISMATCH = "IMPORT_TYPE_MISMATCH"

HEADER = (
    "# sync_map.toml —— 由 bucket_publisher 生成"
    f"（bucketsync publisher {APP_VERSION}）\n"
    "# 根目录 = srcds 运行根目录（srcds_linux 所在目录）；dest 相对它。\n"
)


@dataclass(frozen=True, slots=True)
class SyncMapFile:
    """One ``[[files]]`` block as read from a sync map."""

    key: str
    dest: str | None = None
    sync: bool = True
    sha256: str | None = None


class SyncMapSyntaxError(DomainError):
    """Malformed ``sync_map.toml``; carries the 1-based line/column."""

    code = "IMPORT_SYNTAX_ERROR"
    message_key = "validation.import.syntax_error"

    def __init__(self, message: str, *, line: int = 0, column: int = 0) -> None:
        super().__init__(message, code="IMPORT_SYNTAX_ERROR")
        self.line = line
        self.column = column

    @property
    def params(self) -> dict[str, int]:
        return {"line": self.line, "column": self.column}


# --- escaping / quoting -----------------------------------------------------

_ESCAPES: Mapping[str, str] = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}
_UNESCAPES: Mapping[str, str] = {
    "b": "\b",
    "t": "\t",
    "n": "\n",
    "f": "\f",
    "r": "\r",
    '"': '"',
    "\\": "\\",
}
_HEX = frozenset("0123456789abcdefABCDEF")


def escape_basic_string(value: str) -> str:
    """Escape ``value`` for a TOML basic string (quotes not added)."""
    out: list[str] = []
    for char in value:
        escaped = _ESCAPES.get(char)
        if escaped is not None:
            out.append(escaped)
            continue
        codepoint = ord(char)
        if codepoint <= 0x1F or codepoint == 0x7F:
            out.append(f"\\u{codepoint:04X}")
        else:
            out.append(char)
    return "".join(out)


def quote_basic_string(value: str) -> str:
    """``value`` as a TOML basic string literal, including the quotes."""
    return '"' + escape_basic_string(value) + '"'


# --- render -----------------------------------------------------------------


def render_sync_map(
    entries: Iterable[MapEntry | SyncMapFile],
    *,
    include_header: bool = True,
    filename_encoding: str = "url",
) -> str:
    """Render the canonical ``sync_map.toml`` text for ``entries``.

    Entries are the caller's already-gated set (the §4.6 export gate lives in
    ``ExportService``); this function does not filter by status.  They are
    ordered by ``(effective_dest, key)`` so two runs produce byte-identical
    output.  An empty set renders ``""`` -- the caller must report
    ``EXPORT_EMPTY`` instead of writing an empty file.
    """
    rows: list[tuple[str, str, bool, str | None]] = []
    for entry in entries:
        key = entry.key
        effective, issues = resolve_dest(
            entry.dest, key, filename_encoding=filename_encoding
        )
        errors = tuple(
            issue for issue in issues if issue.severity is Severity.ERROR
        )
        if errors:
            raise ValidationFailure(errors)
        rows.append((key, effective, bool(entry.sync), entry.sha256))
    if not rows:
        return ""
    rows.sort(key=lambda row: (row[1], row[0]))
    blocks: list[str] = []
    for key, effective, sync, sha256 in rows:
        default_value, default_issues = default_effective_dest(
            key, filename_encoding=filename_encoding
        )
        omit_dest = bool(default_value) and not default_issues and (
            effective == default_value
        )
        lines = ["[[files]]", f"key = {quote_basic_string(key)}"]
        if not omit_dest:
            lines.append(f"dest = {quote_basic_string(effective)}")
        if not sync:
            lines.append("sync = false")
        if sha256:
            lines.append(f"sha256 = {quote_basic_string(sha256)}")
        blocks.append("\n".join(lines))
    body = "\n\n".join(blocks) + "\n"
    if include_header:
        return HEADER + body
    return body


# --- parse helpers ----------------------------------------------------------


@dataclass(slots=True)
class _Field:
    name: str
    value: object
    kind: str  # "string" | "boolean" | "other"
    line: int
    column: int


@dataclass(slots=True)
class _Block:
    index: int
    header_line: int
    fields: dict[str, _Field]


class _LineScanner:
    """Minimal single-line TOML scanner for ``key = value`` statements."""

    def __init__(self, line: str, lineno: int) -> None:
        self.line = line
        self.lineno = lineno
        self.length = len(line)

    def error(self, message: str, column: int) -> SyncMapSyntaxError:
        return SyncMapSyntaxError(
            f"{message} (at line {self.lineno}, column {max(column, 1)})",
            line=self.lineno,
            column=max(column, 1),
        )

    def skip_whitespace(self, index: int) -> int:
        while index < self.length and self.line[index] in " \t":
            index += 1
        return index

    def parse_key_name(self, index: int) -> tuple[str, int]:
        parts: list[str] = []
        while True:
            index = self.skip_whitespace(index)
            if index >= self.length:
                raise self.error("expected a key", index + 1)
            char = self.line[index]
            if char == '"':
                value, index = self.parse_basic_string(index)
                parts.append(value)
            elif char == "'":
                value, index = self.parse_literal_string(index)
                parts.append(value)
            else:
                start = index
                while index < self.length and (
                    self.line[index].isalnum() or self.line[index] in "_-"
                ):
                    index += 1
                if index == start:
                    raise self.error("invalid key character", index + 1)
                parts.append(self.line[start:index])
            index = self.skip_whitespace(index)
            if index < self.length and self.line[index] == ".":
                index += 1
                continue
            break
        return ".".join(parts), index

    def parse_basic_string(self, index: int) -> tuple[str, int]:
        start = index
        if self.line.startswith('"""', index):
            raise self.error("multi-line basic strings are not supported", index + 1)
        index += 1
        out: list[str] = []
        while index < self.length:
            char = self.line[index]
            if char == '"':
                return "".join(out), index + 1
            if char == "\\":
                index += 1
                if index >= self.length:
                    raise self.error("unterminated escape sequence", index)
                escape = self.line[index]
                if escape in _UNESCAPES:
                    out.append(_UNESCAPES[escape])
                    index += 1
                    continue
                if escape in ("u", "U"):
                    width = 4 if escape == "u" else 8
                    digits = self.line[index + 1 : index + 1 + width]
                    if len(digits) != width or any(
                        digit not in _HEX for digit in digits
                    ):
                        raise self.error("invalid unicode escape", index)
                    codepoint = int(digits, 16)
                    if codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
                        raise self.error("invalid unicode scalar value", index)
                    out.append(chr(codepoint))
                    index += 1 + width
                    continue
                raise self.error(f"invalid escape sequence '\\{escape}'", index)
            if ord(char) <= 0x1F and char != "\t":
                raise self.error("control character in string", index + 1)
            out.append(char)
            index += 1
        raise self.error("unterminated basic string", start + 1)

    def parse_literal_string(self, index: int) -> tuple[str, int]:
        start = index
        if self.line.startswith("'''", index):
            raise self.error("multi-line literal strings are not supported", index + 1)
        index += 1
        out: list[str] = []
        while index < self.length:
            char = self.line[index]
            if char == "'":
                return "".join(out), index + 1
            if ord(char) <= 0x1F and char != "\t":
                raise self.error("control character in string", index + 1)
            out.append(char)
            index += 1
        raise self.error("unterminated literal string", start + 1)

    def parse_value(self, index: int) -> tuple[object, str, int]:
        index = self.skip_whitespace(index)
        if index >= self.length or self.line[index] == "#":
            raise self.error("missing value", index + 1)
        char = self.line[index]
        if char == '"':
            value, index = self.parse_basic_string(index)
            return value, "string", index
        if char == "'":
            value, index = self.parse_literal_string(index)
            return value, "string", index
        for literal, value in (("true", True), ("false", False)):
            if self.line.startswith(literal, index):
                end = index + len(literal)
                if end >= self.length or self.line[end] in " \t#":
                    return value, "boolean", end
        # Any other TOML value (number/array/datetime/...) is syntactically
        # valid TOML but the wrong type for our four fields; keep it opaque and
        # let the caller report a per-entry semantic skip.
        remainder = self.line[index:]
        comment = remainder.find("#")
        if comment >= 0:
            remainder = remainder[:comment]
        if remainder.strip() == "":
            raise self.error("missing value", index + 1)
        return remainder.strip(), "other", self.length


def _parse_assignment(
    line: str, lineno: int
) -> tuple[str, object, str, int, int]:
    scanner = _LineScanner(line, lineno)
    index = scanner.skip_whitespace(0)
    column = index + 1
    name, index = scanner.parse_key_name(index)
    index = scanner.skip_whitespace(index)
    if index >= scanner.length or scanner.line[index] != "=":
        raise scanner.error("expected '='", index + 1)
    value, kind, index = scanner.parse_value(index + 1)
    index = scanner.skip_whitespace(index)
    if index < scanner.length and scanner.line[index] == "#":
        index = scanner.length
    if index < scanner.length:
        raise scanner.error("unexpected trailing characters", index + 1)
    return name, value, kind, lineno, column


def _parse_header(line: str, lineno: int, column: int) -> tuple[str, bool]:
    text = line.strip()
    if not text.startswith("["):
        raise SyncMapSyntaxError(
            f"expected a table header (at line {lineno}, column {column})",
            line=lineno,
            column=column,
        )
    if text.startswith("[["):
        end = text.find("]]")
        if end < 0:
            raise SyncMapSyntaxError(
                f"unterminated table header (at line {lineno}, column {column})",
                line=lineno,
                column=column,
            )
        inner = text[2:end].strip()
        tail = text[end + 2 :].strip()
        is_array = True
    else:
        end = text.find("]")
        if end < 0:
            raise SyncMapSyntaxError(
                f"unterminated table header (at line {lineno}, column {column})",
                line=lineno,
                column=column,
            )
        inner = text[1:end].strip()
        tail = text[end + 1 :].strip()
        is_array = False
    if tail and not tail.startswith("#"):
        raise SyncMapSyntaxError(
            f"unexpected characters after table header "
            f"(at line {lineno}, column {column})",
            line=lineno,
            column=column,
        )
    name = _unquote_header_name(inner, lineno, column)
    return name, is_array


def _unquote_header_name(inner: str, lineno: int, column: int) -> str:
    if len(inner) >= 2 and inner[0] == '"' and inner[-1] == '"':
        scanner = _LineScanner(inner, lineno)
        value, index = scanner.parse_basic_string(0)
        if index != len(inner):
            raise scanner.error("invalid quoted table name", index + 1)
        return value
    if len(inner) >= 2 and inner[0] == "'" and inner[-1] == "'":
        scanner = _LineScanner(inner, lineno)
        value, index = scanner.parse_literal_string(0)
        if index != len(inner):
            raise scanner.error("invalid quoted table name", index + 1)
        return value
    if inner == "":
        raise SyncMapSyntaxError(
            f"empty table name (at line {lineno}, column {column})",
            line=lineno,
            column=column,
        )
    return inner


def _decode(source: str | bytes) -> str:
    if isinstance(source, bytes):
        try:
            text = source.decode("utf-8")
        except UnicodeDecodeError as exc:
            prefix = source[: exc.start]
            line = prefix.count(b"\n") + 1
            column = exc.start - prefix.rfind(b"\n")
            raise SyncMapSyntaxError(
                f"invalid UTF-8 at line {line}, column {column}",
                line=line,
                column=column,
            ) from None
    else:
        text = source
    text = text.replace("\r\n", "\n")
    if text.startswith("\ufeff"):
        raise SyncMapSyntaxError(
            "byte-order mark is not allowed (at line 1, column 1)",
            line=1,
            column=1,
        )
    if "\r" in text:
        index = text.index("\r")
        line = text[:index].count("\n") + 1
        column = index - text.rfind("\n", 0, index)
        raise SyncMapSyntaxError(
            f"lone carriage return (at line {line}, column {column})",
            line=line,
            column=column,
        )
    return text


def _type_mismatch(block: _Block, field: _Field) -> ValidationIssue:
    return make_issue(
        "IMPORT_ENTRY_SKIPPED",
        severity=Severity.ERROR,
        field=field.name,
        params={"index": block.index, "code": TYPE_MISMATCH},
    )


def _process_block(
    block: _Block,
    issues: list[ValidationIssue],
) -> SyncMapFile | None:
    """Validate one block; append issues and return the entry (or ``None``)."""
    fields = dict(block.fields)
    # Historical names are remapped before validation (§11); the map is empty
    # in v1 but the mechanism is wired so a rename never needs parser changes.
    for legacy, replacement in LEGACY_FIELD_MAP.items():
        if legacy in fields:
            issues.append(
                make_issue(
                    "IMPORT_LEGACY_FIELD",
                    field=legacy,
                    params={"field": legacy, "index": block.index},
                )
            )
            if replacement not in fields:
                original = fields.pop(legacy)
                fields[replacement] = _Field(
                    replacement,
                    original.value,
                    original.kind,
                    original.line,
                    original.column,
                )
    for name, field in block.fields.items():
        if name in ALLOWED_FIELDS or name in LEGACY_FIELD_MAP:
            continue
        issues.append(
            make_issue(
                "IMPORT_UNKNOWN_FIELD",
                field=name,
                params={"field": name, "index": block.index},
            )
        )
    key_field = fields.get("key")
    if key_field is None:
        issues.append(
            make_issue(
                "IMPORT_MISSING_KEY",
                field="key",
                params={"index": block.index, "line": block.header_line},
            )
        )
        return None
    # Only the four known fields have a schema; an unknown field may hold any
    # TOML value and is merely warned about above (§11).
    for name in ALLOWED_FIELDS:
        field = fields.get(name)
        if field is None:
            continue
        expected = "boolean" if name == "sync" else "string"
        if field.kind != expected:
            issues.append(_type_mismatch(block, field))
            return None
    key = str(key_field.value).strip()
    dest_value = fields.get("dest")
    dest = str(dest_value.value).strip() if dest_value is not None else None
    if dest == "":
        dest = None
    sync_value = fields.get("sync")
    sync = bool(sync_value.value) if sync_value is not None else True
    sha_field = fields.get("sha256")
    sha256 = str(sha_field.value) if sha_field is not None else None
    if sha256 == "":
        sha256 = None
    validation_issues = validate_entry(key, dest, sync, sha256)
    errors = tuple(
        issue for issue in validation_issues if issue.severity is Severity.ERROR
    )
    if errors:
        issues.append(
            make_issue(
                "IMPORT_ENTRY_SKIPPED",
                severity=Severity.ERROR,
                field=errors[0].field,
                params={"index": block.index, "code": errors[0].code},
            )
        )
        return None
    issues.extend(validation_issues)
    normalized = normalize_sha256(sha256)
    return SyncMapFile(key=key, dest=dest, sync=sync, sha256=normalized)


def parse_sync_map(
    source: str | bytes,
) -> tuple[list[SyncMapFile], tuple[ValidationIssue, ...]]:
    """Parse a sync map into entries plus non-fatal issues.

    Raises :class:`SyncMapSyntaxError` (line/column) for malformed TOML: the
    caller must apply nothing in that case (all-or-nothing).  Semantic problems
    are returned as issues: an entry with an error is skipped with
    ``IMPORT_ENTRY_SKIPPED`` (``params["code"]`` carries the underlying code),
    unknown fields/tables produce ``IMPORT_UNKNOWN_FIELD`` warnings, and a file
    without any ``[[files]]`` produces ``IMPORT_MISSING_FILES``.
    """
    text = _decode(source)
    issues: list[ValidationIssue] = []
    blocks: list[_Block] = []
    current: _Block | None = None
    ignoring_table = False
    for lineno, raw_line in enumerate(text.split("\n"), start=1):
        stripped = raw_line.strip()
        if stripped == "" or stripped.startswith("#"):
            continue
        column = len(raw_line) - len(raw_line.lstrip()) + 1
        if stripped.startswith("["):
            name, is_array = _parse_header(raw_line, lineno, column)
            if name == "files" and is_array:
                current = _Block(
                    index=len(blocks) + 1, header_line=lineno, fields={}
                )
                blocks.append(current)
                ignoring_table = False
            else:
                issues.append(
                    make_issue(
                        "IMPORT_UNKNOWN_FIELD",
                        field=name,
                        params={"field": name},
                    )
                )
                current = None
                ignoring_table = True
            continue
        if ignoring_table or current is None:
            # A top-level key (or one inside an unknown table) is tolerated but
            # never imported; the export drops it (§11).
            try:
                name, _, _, _, _ = _parse_assignment(raw_line, lineno)
            except SyncMapSyntaxError:
                raise
            issues.append(
                make_issue(
                    "IMPORT_UNKNOWN_FIELD",
                    field=name,
                    params={"field": name},
                )
            )
            continue
        name, value, kind, line, key_column = _parse_assignment(raw_line, lineno)
        if name in current.fields:
            raise SyncMapSyntaxError(
                f"duplicate key '{name}' (at line {line}, column {key_column})",
                line=line,
                column=key_column,
            )
        current.fields[name] = _Field(name, value, kind, line, key_column)
    if not blocks:
        issues.append(make_issue("IMPORT_MISSING_FILES", params={}))
        return [], tuple(issues)
    entries: list[SyncMapFile] = []
    placed: list[tuple[_Block, SyncMapFile | None]] = []
    for block in blocks:
        entry = _process_block(block, issues)
        placed.append((block, entry))
        if entry is not None:
            entries.append(entry)
    # §4.7 IMPORT_DUPLICATE_DEST: enabled entries in the imported file that
    # share one effective destination.  It is a warning (the workspace-level
    # DEST_CONFLICT_DUPLICATE gate is what blocks export/publish) and follows
    # the §4.5 comparison rule (disabled entries do not participate).
    groups: dict[str, list[int]] = {}
    for block, entry in placed:
        if entry is None or not entry.sync:
            continue
        effective, dest_issues = resolve_dest(entry.dest, entry.key)
        if not effective:
            continue
        if any(issue.severity is Severity.ERROR for issue in dest_issues):
            continue
        groups.setdefault(effective, []).append(block.index)
    for dest, indexes in groups.items():
        if len(indexes) < 2:
            continue
        issues.append(
            make_issue(
                "IMPORT_DUPLICATE_DEST",
                field="dest",
                params={"dest": dest, "indexes": ",".join(str(i) for i in indexes)},
            )
        )
    return entries, tuple(issues)


__all__ = [
    "ALLOWED_FIELDS",
    "HEADER",
    "LEGACY_FIELD_MAP",
    "SyncMapFile",
    "SyncMapSyntaxError",
    "TYPE_MISMATCH",
    "escape_basic_string",
    "parse_sync_map",
    "quote_basic_string",
    "render_sync_map",
]
