"""Tests for ``domain.validation`` (DOMAIN-MODEL sections 4.1/4.4/4.5/4.7)."""

from __future__ import annotations

import pytest

from bucket_publisher.domain import validation
from bucket_publisher.domain.models import EntryStatus, MapEntry, Severity
from bucket_publisher.domain.validation import (
    KEY_BYTES_LIMIT,
    entries_with_errors,
    find_dest_conflicts,
    make_issue,
    message_key_for,
    normalize_sha256,
    severity_of,
    validate_dest,
    validate_entry,
    validate_key,
    validate_map_entry,
    validate_publish_prerequisites,
    validate_sha256,
    validate_sync,
)

SHA_LOWER = "9f2c4d0b6a1e8c3f5d7b9a0c2e4f6a8b0c2d4e6f8a0b2c4d6e8f0a2b4c6d8e0f"
SHA_UPPER = SHA_LOWER.upper()


def codes(issues) -> list[str]:
    return [issue.code for issue in issues]


def only(issues, code: str):
    matches = [issue for issue in issues if issue.code == code]
    assert len(matches) == 1, f"expected one {code} in {codes(issues)}"
    return matches[0]


# --- key (§4.1) -------------------------------------------------------------


@pytest.mark.parametrize("key", ["a.vpk", "maps/c1m1_hotel.vpk", "地图/说明.vpk", "a b.vpk"])
def test_valid_keys_have_no_issues(key: str) -> None:
    assert validate_key(key) == ()


def test_key_empty() -> None:
    for key in ("", "   ", "\t\n"):
        issue = only(validate_key(key), "KEY_EMPTY")
        assert issue.field == "key"
        assert issue.severity is Severity.ERROR


def test_key_too_long_counts_utf8_bytes() -> None:
    assert validate_key("a" * KEY_BYTES_LIMIT) == ()
    issue = only(validate_key("a" * (KEY_BYTES_LIMIT + 1)), "KEY_TOO_LONG")
    assert issue.params == {"bytes": KEY_BYTES_LIMIT + 1, "limit": KEY_BYTES_LIMIT}
    # 342 Chinese characters are 1026 UTF-8 bytes.
    assert "KEY_TOO_LONG" in codes(validate_key("图" * 342))


def test_key_url_scheme() -> None:
    issue = only(validate_key("https://example.com/a.vpk"), "KEY_URL_SCHEME")
    assert issue.params == {"scheme": "https"}
    assert only(validate_key("s3://bucket/a.vpk"), "KEY_URL_SCHEME").params["scheme"] == "s3"


def test_key_leading_slash() -> None:
    assert "KEY_LEADING_SLASH" in codes(validate_key("/maps/a.vpk"))


def test_key_backslash() -> None:
    issue = only(validate_key("maps\\a.vpk"), "KEY_BACKSLASH")
    assert issue.params == {"index": 4}


@pytest.mark.parametrize("char", ["\x00", "\x01", "\x1f", "\x7f"])
def test_key_control_char(char: str) -> None:
    issue = only(validate_key(f"maps/a{char}.vpk"), "KEY_CONTROL_CHAR")
    assert issue.params == {"codepoint": ord(char)}


@pytest.mark.parametrize("key", ["a/./b", "a/../b", "maps/..", "./a"])
def test_key_dot_segment(key: str) -> None:
    assert "KEY_DOT_SEGMENT" in codes(validate_key(key))


def test_key_empty_segment() -> None:
    issue = only(validate_key("a//b"), "KEY_EMPTY_SEGMENT")
    assert issue.params == {"index": 2}


def test_key_prefix_only() -> None:
    assert "KEY_PREFIX_ONLY" in codes(validate_key("maps/"))
    # A leading slash is reported as such, not also as an empty segment.
    assert "KEY_EMPTY_SEGMENT" not in codes(validate_key("/maps/a.vpk"))


def test_key_edge_whitespace_warning() -> None:
    issue = only(validate_key(" maps/a.vpk "), "KEY_EDGE_WHITESPACE")
    assert issue.severity is Severity.WARNING


def test_key_not_nfc_warning() -> None:
    nfd = "cafe\u0301.vpk"
    issue = only(validate_key(nfd), "KEY_NOT_NFC")
    assert issue.severity is Severity.WARNING
    assert "bytes_nfc" in issue.params
    assert "KEY_NOT_NFC" not in codes(validate_key("caf\u00e9.vpk"))


def test_key_collects_multiple_issues() -> None:
    issues = validate_key("/http://a\\b//c/../d/")
    found = set(codes(issues))
    assert {
        "KEY_LEADING_SLASH",
        "KEY_URL_SCHEME",
        "KEY_BACKSLASH",
        "KEY_DOT_SEGMENT",
        "KEY_PREFIX_ONLY",
    } <= found


def test_validate_key_requires_str() -> None:
    with pytest.raises(TypeError):
        validate_key(123)  # type: ignore[arg-type]


# --- sha256 (§4.4) ----------------------------------------------------------


def test_sha256_blank_allowed() -> None:
    assert validate_sha256(None) == ()
    assert validate_sha256("") == ()


def test_sha256_lowercase_valid() -> None:
    assert validate_sha256(SHA_LOWER) == ()


def test_sha256_uppercase_warns_normalized() -> None:
    issue = only(validate_sha256(SHA_UPPER), "SHA256_NORMALIZED")
    assert issue.severity is Severity.WARNING
    assert issue.field == "sha256"


@pytest.mark.parametrize("value", ["abc", "g" * 64, SHA_LOWER[:63], SHA_LOWER + "0"])
def test_sha256_invalid_format(value: str) -> None:
    issue = only(validate_sha256(value), "SHA256_INVALID_FORMAT")
    assert issue.params == {"length": len(value)}


def test_sha256_rejects_python_int_quirks() -> None:
    # int(x, 16) would accept underscores; the scalar check must not.
    assert "SHA256_INVALID_FORMAT" in codes(validate_sha256("_" + SHA_LOWER[1:]))
    assert "SHA256_INVALID_FORMAT" in codes(validate_sha256("+" + SHA_LOWER[1:]))


def test_normalize_sha256() -> None:
    assert normalize_sha256(SHA_UPPER) == SHA_LOWER
    assert normalize_sha256(SHA_LOWER) == SHA_LOWER
    assert normalize_sha256(None) is None
    assert normalize_sha256("") is None
    assert normalize_sha256("not-a-hash") is None
    assert normalize_sha256("_" * 64) is None


# --- sync -------------------------------------------------------------------


def test_sync_accepts_real_booleans() -> None:
    assert validate_sync(True) == ()
    assert validate_sync(False) == ()


@pytest.mark.parametrize("value", [0, 1, "true", None])
def test_sync_rejects_non_booleans(value) -> None:
    issue = only(validate_sync(value), "SYNC_INVALID")
    assert issue.params["value"] == repr(value)


# --- dest passthrough -------------------------------------------------------


def test_validate_dest_omitted_uses_default() -> None:
    assert validate_dest(None, "maps/a.vpk") == ()
    assert validate_dest("", "maps/a.vpk") == ()


def test_validate_dest_reports_codes() -> None:
    assert "DEST_ABSOLUTE" in codes(validate_dest("/x.vpk", "maps/a.vpk"))
    assert "DEST_DRIVE" in codes(validate_dest("C:/x.vpk", "maps/a.vpk"))


# --- validate_entry ---------------------------------------------------------


def test_validate_entry_happy_path() -> None:
    assert validate_entry("maps/a.vpk", "left4dead2/addons/a.vpk", True, SHA_LOWER) == ()
    assert validate_entry("maps/a.vpk", None, False, None) == ()


def test_validate_entry_aggregates_all_fields() -> None:
    issues = validate_entry("", "/abs", "yes", "zz")  # type: ignore[arg-type]
    found = set(codes(issues))
    assert {"KEY_EMPTY", "DEST_ABSOLUTE", "SHA256_INVALID_FORMAT", "SYNC_INVALID"} <= found


def test_validate_entry_empty_key_skips_default_dest_noise() -> None:
    issues = validate_entry("", None)
    assert codes(issues) == ["KEY_EMPTY"]


def test_validate_entry_explicit_dest_still_checked_with_empty_key() -> None:
    found = set(codes(validate_entry("", "/abs")))
    assert {"KEY_EMPTY", "DEST_ABSOLUTE"} == found


def test_validate_map_entry_wrapper() -> None:
    entry = MapEntry(
        profile_id=1,
        key="maps/a.vpk",
        dest="left4dead2/addons/a.vpk",
        sync=True,
        sha256=SHA_UPPER,
    )
    assert codes(validate_map_entry(entry)) == ["SHA256_NORMALIZED"]


# --- message_key / severity (§4.7) -----------------------------------------


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("KEY_DOT_SEGMENT", "validation.key.dot_segment"),
        ("DEST_ROOT_ESCAPE", "validation.dest.root_escape"),
        ("DEST_CONFLICT_DUPLICATE", "validation.dest.conflict_duplicate"),
        ("SHA256_INVALID_FORMAT", "validation.sha256.invalid_format"),
        ("SYNC_INVALID", "validation.sync.invalid"),
        ("PART_SIZE_OUT_OF_RANGE", "validation.part_size.out_of_range"),
        ("ENTRY_LOCAL_FILE_MISSING", "validation.entry.local_file_missing"),
        ("IMPORT_SYNTAX_ERROR", "validation.import.syntax_error"),
        ("EXPORT_EMPTY", "validation.export.empty"),
        ("EXPORT_NEVER_UPLOADED", "validation.export.never_uploaded"),
        ("CRED_SESSION_EXPIRED", "credential.session_expired"),
        ("UPLOAD_PART_COUNT_OVERFLOW", "upload.err.part_count_overflow"),
        ("STORE_WAL_UNAVAILABLE", "store.wal_unavailable"),
        ("SOMETHING_NEW", "validation.something_new"),
    ],
)
def test_message_key_for(code: str, expected: str) -> None:
    assert message_key_for(code) == expected


def test_make_issue_defaults() -> None:
    issue = make_issue("DEST_CASE_COLLISION", field="dest", params={"dest": "a"})
    assert issue.severity is Severity.WARNING
    assert issue.message_key == "validation.dest.case_collision"
    assert issue.params == {"dest": "a"}
    override = make_issue("DEST_CASE_COLLISION", severity=Severity.ERROR)
    assert override.severity is Severity.ERROR


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("KEY_EMPTY", Severity.ERROR),
        ("DEST_TOO_LONG", Severity.WARNING),
        ("ENTRY_NOT_UPLOADED", Severity.INFO),
        ("UNKNOWN_CODE", Severity.ERROR),
    ],
)
def test_severity_of(code: str, expected: Severity) -> None:
    assert severity_of(code) is expected


def test_entries_with_errors() -> None:
    warning = make_issue("KEY_EDGE_WHITESPACE")
    assert entries_with_errors([warning]) is False
    assert entries_with_errors([warning, make_issue("KEY_EMPTY")]) is True
    assert entries_with_errors([]) is False


# --- ENTRY_LOCAL_FILE_MISSING (§4.6) ---------------------------------------


def test_publish_prerequisites_disabled_entry_is_not_gated() -> None:
    entry = MapEntry(profile_id=1, key="maps/a.vpk", sync=False)
    assert validate_publish_prerequisites(entry) == ()


def test_publish_prerequisites_missing_local_path() -> None:
    entry = MapEntry(profile_id=1, key="maps/a.vpk", sync=True, local_path=None)
    issue = only(validate_publish_prerequisites(entry), "ENTRY_LOCAL_FILE_MISSING")
    assert issue.severity is Severity.ERROR
    assert issue.params == {"key": "maps/a.vpk"}


def test_publish_prerequisites_deleted_local_file_includes_basename() -> None:
    entry = MapEntry(
        profile_id=1,
        key="maps/a.vpk",
        sync=True,
        local_path="C:/work/maps/a.vpk",
    )
    assert validate_publish_prerequisites(entry, local_path_exists=True) == ()
    issue = only(
        validate_publish_prerequisites(entry, local_path_exists=False),
        "ENTRY_LOCAL_FILE_MISSING",
    )
    assert issue.params == {"key": "maps/a.vpk", "basename": "a.vpk"}


# --- find_dest_conflicts (§4.5) --------------------------------------------


def _entry(entry_id: int | None, key: str, dest: str | None, sync: bool = True,
           profile_id: int = 1) -> MapEntry:
    return MapEntry(
        profile_id=profile_id, key=key, dest=dest, sync=sync, id=entry_id
    )


def test_find_dest_conflicts_duplicate_is_two_errors() -> None:
    entries = [
        _entry(1, "maps/a.vpk", "left4dead2/addons/a.vpk"),
        _entry(2, "maps/a.vpk", "left4dead2/addons/"),
    ]
    issues = find_dest_conflicts(entries)
    assert codes(issues) == ["DEST_CONFLICT_DUPLICATE", "DEST_CONFLICT_DUPLICATE"]
    assert issues[0].params == {
        "other_entry_id": 2,
        "dest": "left4dead2/addons/a.vpk",
    }
    assert issues[1].params == {
        "other_entry_id": 1,
        "dest": "left4dead2/addons/a.vpk",
    }
    assert all(issue.severity is Severity.ERROR for issue in issues)
    assert all(issue.field == "dest.conflict" for issue in issues)


def test_find_dest_conflicts_case_collision_is_warning() -> None:
    entries = [
        _entry(1, "maps/A.vpk", "left4dead2/addons/A.vpk"),
        _entry(2, "maps/a.vpk", "left4dead2/addons/a.vpk"),
    ]
    issues = find_dest_conflicts(entries)
    assert codes(issues) == ["DEST_CASE_COLLISION", "DEST_CASE_COLLISION"]
    assert all(issue.severity is Severity.WARNING for issue in issues)


def test_find_dest_conflicts_ignores_disabled_entries() -> None:
    entries = [
        _entry(1, "maps/a.vpk", "left4dead2/addons/a.vpk", sync=True),
        _entry(2, "maps/b.vpk", "left4dead2/addons/a.vpk", sync=False),
    ]
    assert find_dest_conflicts(entries) == ()


def test_find_dest_conflicts_same_key_is_not_a_conflict() -> None:
    entries = [
        _entry(1, "maps/a.vpk", "left4dead2/addons/one.vpk"),
        _entry(2, "maps/a.vpk", "left4dead2/addons/two.vpk"),
    ]
    assert find_dest_conflicts(entries) == ()


def test_find_dest_conflicts_isolated_by_profile() -> None:
    entries = [
        _entry(1, "maps/a.vpk", "left4dead2/addons/a.vpk", profile_id=1),
        _entry(2, "maps/b.vpk", "left4dead2/addons/a.vpk", profile_id=2),
    ]
    assert find_dest_conflicts(entries) == ()


def test_find_dest_conflicts_skips_invalid_dest() -> None:
    entries = [
        _entry(1, "maps/a.vpk", "/absolute.vpk"),
        _entry(2, "maps/b.vpk", "/absolute.vpk"),
    ]
    assert find_dest_conflicts(entries) == ()


def test_find_dest_conflicts_falls_back_to_position_without_ids() -> None:
    entries = [
        _entry(None, "maps/a.vpk", "left4dead2/addons/a.vpk"),
        _entry(None, "maps/b.vpk", "left4dead2/addons/a.vpk"),
    ]
    issues = find_dest_conflicts(entries)
    assert issues[0].params["other_entry_id"] == 2
    assert issues[1].params["other_entry_id"] == 1


def test_find_dest_conflicts_three_way() -> None:
    entries = [
        _entry(1, "maps/a.vpk", "left4dead2/addons/x.vpk"),
        _entry(2, "maps/b.vpk", "left4dead2/addons/x.vpk"),
        _entry(3, "maps/c.vpk", "left4dead2/addons/x.vpk"),
    ]
    # Three pairs, both sides each: 6 issues.
    assert len(find_dest_conflicts(entries)) == 6


def test_internal_transition_code_is_registered() -> None:
    # status.py raises no exceptions for illegal transitions; its guard code is
    # registered here with an error default so the UI can render it.
    assert EntryStatus.DRAFT.value == "draft"
    assert validation.ISSUE_SEVERITIES["ENTRY_INVALID_TRANSITION"] is Severity.ERROR
