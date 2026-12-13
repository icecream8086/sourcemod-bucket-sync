"""Tests for ``domain.dest`` (DOMAIN-MODEL sections 4.2-4.3)."""

from __future__ import annotations

import pytest

from bucket_publisher.domain.dest import (
    DEFAULT_DEST_PREFIX,
    DEST_SEGMENT_BYTES_LIMIT,
    DEST_TOTAL_BYTES_LIMIT,
    default_dest,
    default_effective_dest,
    dest_issue,
    effective_dest,
    is_default_dest,
    is_rename,
    key_basename,
    message_key_for_dest,
    normalize_dest,
    resolve_dest,
)
from bucket_publisher.domain.models import MapEntry, Severity


def codes(issues) -> list[str]:
    return [issue.code for issue in issues]


def only(issues, code: str):
    matches = [issue for issue in issues if issue.code == code]
    assert len(matches) == 1, f"expected exactly one {code} in {codes(issues)}"
    return matches[0]


# --- default dest formula (§4.3, map_entries.feature) -----------------------


def test_key_basename() -> None:
    assert key_basename("maps/c1m1_hotel.vpk") == "c1m1_hotel.vpk"
    assert key_basename("no-slash.vpk") == "no-slash.vpk"
    assert key_basename("a/b/") == ""


def test_default_dest_formula() -> None:
    assert default_dest("maps/a.vpk") == "left4dead2/addons/a.vpk"
    assert default_dest("materials/x/y.vmt") == "left4dead2/addons/y.vmt"
    assert default_dest("file.vpk") == DEFAULT_DEST_PREFIX + "file.vpk"


@pytest.mark.parametrize(
    ("key", "raw", "expected"),
    [
        ("maps/a.vpk", None, "left4dead2/addons/a.vpk"),
        ("maps/a.vpk", "left4dead2/addons/", "left4dead2/addons/a.vpk"),
        (
            "maps/a.vpk",
            "left4dead2/addons/renamed.vpk",
            "left4dead2/addons/renamed.vpk",
        ),
        ("materials/x/y.vmt", "left4dead2/materials/", "left4dead2/materials/y.vmt"),
    ],
)
def test_feature_default_dest_table(key: str, raw, expected: str) -> None:
    value, issues = resolve_dest(raw, key)
    assert value == expected
    assert codes(issues) == []


# --- normalize_dest: happy paths -------------------------------------------


def test_blank_dest_means_omitted() -> None:
    for raw in (None, "", "   ", "\t"):
        value, issues = normalize_dest(raw)
        assert value == ""
        assert issues == ()


def test_normalize_drops_empty_and_dot_segments() -> None:
    assert normalize_dest("a//b/./c")[0] == "a/b/c"
    assert normalize_dest("./a")[0] == "a"
    assert normalize_dest("a/.")[0] == "a"


def test_normalize_resolves_inner_parent_segments() -> None:
    assert normalize_dest("a/b/../c")[0] == "a/c"
    assert normalize_dest("a/../b")[0] == "b"


def test_normalize_keeps_directory_semantics() -> None:
    value, issues = normalize_dest("left4dead2/addons/")
    assert value == "left4dead2/addons/"
    assert issues == ()


def test_normalize_unicode_passthrough() -> None:
    value, issues = normalize_dest("left4dead2/addons/地图/说明.vpk")
    assert value == "left4dead2/addons/地图/说明.vpk"
    assert issues == ()


def test_normalize_idempotent() -> None:
    for raw in ("a//b/./c", "left4dead2/addons/", "a/b/../c", "地图/a.vpk"):
        first, issues = normalize_dest(raw)
        assert not issues
        second, issues2 = normalize_dest(first)
        assert second == first
        assert issues2 == ()


def test_normalize_edge_whitespace_warns_and_trims() -> None:
    value, issues = normalize_dest("  left4dead2/addons/a.vpk  ")
    assert value == "left4dead2/addons/a.vpk"
    issue = only(issues, "DEST_EDGE_WHITESPACE")
    assert issue.severity is Severity.WARNING
    assert issue.field == "dest"


# --- normalize_dest: errors -------------------------------------------------


def test_normalize_absolute() -> None:
    value, issues = normalize_dest("/etc/passwd")
    assert value == ""
    assert "DEST_ABSOLUTE" in codes(issues)


def test_normalize_drive() -> None:
    value, issues = normalize_dest("C:/Windows/system32")
    assert value == ""
    issue = only(issues, "DEST_DRIVE")
    assert issue.params["drive"] == "C:"


def test_normalize_backslash_reports_index() -> None:
    value, issues = normalize_dest("addons\\a.vpk")
    assert value == ""
    issue = only(issues, "DEST_BACKSLASH")
    assert issue.params["index"] == 6


@pytest.mark.parametrize("char", ["\x00", "\x1f", "\x7f", "\n", "\t"])
def test_normalize_control_chars(char: str) -> None:
    value, issues = normalize_dest(f"addons/a{char}.vpk")
    assert value == ""
    issue = only(issues, "DEST_CONTROL_CHAR")
    assert issue.params["codepoint"] == ord(char)


@pytest.mark.parametrize("raw", ["../x", "a/../../b", "%2e%2e/x"])
def test_normalize_root_escape(raw: str) -> None:
    value, issues = normalize_dest(raw)
    assert value == ""
    assert "DEST_ROOT_ESCAPE" in codes(issues)


def test_normalize_dest_that_collapses_to_root_is_escape() -> None:
    value, issues = normalize_dest("a/..")
    assert value == ""
    assert only(issues, "DEST_ROOT_ESCAPE").params["index"] == 1


def test_normalize_percent_decode() -> None:
    assert normalize_dest("left4dead2/addons/a%20b.vpk")[0] == (
        "left4dead2/addons/a b.vpk"
    )
    assert normalize_dest("%E5%9C%B0%E5%9B%BE.vpk")[0] == "地图.vpk"


def test_normalize_percent_decoded_slash_is_revalidated() -> None:
    # %2F introduces separators; the decoded value goes back through step 2.
    value, issues = normalize_dest("addons%2Fa%2F..%2F..%2Fb")
    assert value == "b"
    assert issues == ()


def test_normalize_percent_decoded_escape_is_rejected() -> None:
    value, issues = normalize_dest("a/%2e%2e/%2e%2e/b")
    assert value == ""
    assert "DEST_ROOT_ESCAPE" in codes(issues)


@pytest.mark.parametrize("raw", ["a/%zz", "a/%4", "a/%"])
def test_normalize_bad_percent_escape(raw: str) -> None:
    value, issues = normalize_dest(raw)
    assert value == ""
    issue = only(issues, "DEST_BAD_PERCENT_ESCAPE")
    assert "escape" in issue.params


def test_normalize_raw_mode_keeps_percent_literal() -> None:
    value, issues = normalize_dest("addons/a%20b.vpk", filename_encoding="raw")
    assert value == "addons/a%20b.vpk"
    assert issues == ()


def test_normalize_percent_utf8_invalid_bytes() -> None:
    value, issues = normalize_dest("addons/%FF.vpk")
    assert value == ""
    assert "DEST_BAD_PERCENT_ESCAPE" in codes(issues)


def test_normalize_segment_too_long_counts_bytes() -> None:
    assert normalize_dest("a" * DEST_SEGMENT_BYTES_LIMIT)[0] == (
        "a" * DEST_SEGMENT_BYTES_LIMIT
    )
    value, issues = normalize_dest("a" * (DEST_SEGMENT_BYTES_LIMIT + 1))
    assert value == ""
    issue = only(issues, "DEST_SEGMENT_TOO_LONG")
    assert issue.params == {
        "bytes": DEST_SEGMENT_BYTES_LIMIT + 1,
        "limit": DEST_SEGMENT_BYTES_LIMIT,
        "index": 1,
    }


def test_normalize_segment_too_long_multibyte() -> None:
    # 128 Chinese characters are 384 UTF-8 bytes, above the 255-byte segment cap.
    value, issues = normalize_dest("地图/" + "图" * 128)
    assert value == ""
    assert only(issues, "DEST_SEGMENT_TOO_LONG").params["bytes"] == 384


def test_normalize_total_too_long_is_a_warning() -> None:
    segment = "a" * 250
    raw = "/".join([segment] * 5)
    value, issues = normalize_dest(raw)
    assert value == raw
    issue = only(issues, "DEST_TOO_LONG")
    assert issue.severity is Severity.WARNING
    assert issue.params["bytes"] == len(raw)
    assert issue.params["limit"] == DEST_TOTAL_BYTES_LIMIT


def test_normalize_rejects_unknown_filename_encoding() -> None:
    with pytest.raises(ValueError):
        normalize_dest("a.vpk", filename_encoding="utf-8")


def test_dest_issue_keys_and_severities() -> None:
    assert message_key_for_dest("DEST_ROOT_ESCAPE") == "validation.dest.root_escape"
    assert message_key_for_dest("DEST_CONFLICT_DUPLICATE") == (
        "validation.dest.conflict_duplicate"
    )
    assert dest_issue("DEST_TOO_LONG").severity is Severity.WARNING
    assert dest_issue("DEST_ABSOLUTE").severity is Severity.ERROR


# --- resolve_dest / effective_dest -----------------------------------------


def test_resolve_directory_appends_key_basename() -> None:
    assert resolve_dest("left4dead2/materials/", "materials/x/y.vmt")[0] == (
        "left4dead2/materials/y.vmt"
    )


def test_resolve_rename() -> None:
    value, _ = resolve_dest("left4dead2/addons/display.vpk", "maps/original.vpk")
    assert value == "left4dead2/addons/display.vpk"
    assert is_rename(value, "maps/original.vpk") is True
    assert is_rename(value, "maps/display.vpk") is False


def test_resolve_default_decodes_key_basename() -> None:
    # §4.3: the formula result must still pass §4.2, so %20 is decoded.
    value, issues = resolve_dest(None, "maps/a%20b.vpk")
    assert value == "left4dead2/addons/a b.vpk"
    assert issues == ()


def test_resolve_directory_does_not_decode_key_basename() -> None:
    # Only the dest string is percent-decoded; the key is an opaque raw name.
    value, issues = resolve_dest("left4dead2/other/", "maps/a%20b.vpk")
    assert value == "left4dead2/other/a%20b.vpk"
    assert issues == ()


def test_resolve_empty_key_cannot_derive_default() -> None:
    value, issues = resolve_dest(None, "")
    assert value == ""
    assert "DEST_ROOT_ESCAPE" in codes(issues)


def test_resolve_bad_dest_returns_no_value() -> None:
    value, issues = resolve_dest("../escape.vpk", "maps/a.vpk")
    assert value == ""
    assert "DEST_ROOT_ESCAPE" in codes(issues)


def test_default_effective_dest_and_is_default_dest() -> None:
    value, issues = default_effective_dest("maps/a.vpk")
    assert value == "left4dead2/addons/a.vpk"
    assert issues == ()
    assert is_default_dest(value, "maps/a.vpk") is True
    assert is_default_dest("left4dead2/addons/other.vpk", "maps/a.vpk") is False
    assert is_default_dest("", "maps/a.vpk") is False


def test_effective_dest_over_map_entry() -> None:
    entry = MapEntry(profile_id=1, key="maps/a.vpk", dest=None)
    assert effective_dest(entry) == ("left4dead2/addons/a.vpk", ())
    renamed = MapEntry(profile_id=1, key="maps/a.vpk", dest="left4dead2/addons/b.vpk")
    assert effective_dest(renamed)[0] == "left4dead2/addons/b.vpk"


def test_effective_dest_reports_dest_issues() -> None:
    entry = MapEntry(profile_id=1, key="maps/a.vpk", dest="/absolute.vpk")
    value, issues = effective_dest(entry)
    assert value == ""
    assert only(issues, "DEST_ABSOLUTE").field == "dest"
