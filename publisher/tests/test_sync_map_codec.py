"""Tests for ``application.sync_map_codec`` (DOMAIN-MODEL section 5)."""

from __future__ import annotations

import ast
import pathlib

import pytest

from bucket_publisher.application import sync_map_codec
from bucket_publisher.application.sync_map_codec import (
    HEADER,
    SyncMapFile,
    SyncMapSyntaxError,
    TYPE_MISMATCH,
    escape_basic_string,
    parse_sync_map,
    quote_basic_string,
    render_sync_map,
)
from bucket_publisher.domain.errors import ValidationFailure
from bucket_publisher.domain.models import MapEntry, Severity
from bucket_publisher.domain.validation import message_key_for

SHA = "9f2c4d0b6a1e8c3f5d7b9a0c2e4f6a8b0c2d4e6f8a0b2c4d6e8f0a2b4c6d8e0f"
SHA_UPPER = SHA.upper()


def codes(issues) -> list[str]:
    return [issue.code for issue in issues]


def only(issues, code: str):
    matches = [issue for issue in issues if issue.code == code]
    assert len(matches) == 1, f"expected one {code} in {codes(issues)}"
    return matches[0]


def entry(key: str, **kwargs) -> MapEntry:
    return MapEntry(profile_id=1, key=key, **kwargs)


# --- escaping / quoting -----------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "escaped"),
    [
        ("plain", "plain"),
        ('a"b', 'a\\"b'),
        ("a\\b", "a\\\\b"),
        ("a\tb", "a\\tb"),
        ("a\nb", "a\\nb"),
        ("a\rb", "a\\rb"),
        ("a\x00b", "a\\u0000b"),
        ("a\x7fb", "a\\u007Fb"),
        ("地图/a.vpk", "地图/a.vpk"),
    ],
)
def test_escape_basic_string(raw: str, escaped: str) -> None:
    assert escape_basic_string(raw) == escaped
    assert quote_basic_string(raw) == f'"{escaped}"'


# --- render -----------------------------------------------------------------


def test_render_omits_defaults_and_keeps_field_order() -> None:
    text = render_sync_map(
        [
            entry(
                "maps/a.vpk",
                dest="left4dead2/addons/",
                sync=True,
                sha256=SHA.upper(),
            )
        ],
        include_header=False,
    )
    assert text == (
        '[[files]]\nkey = "maps/a.vpk"\nsha256 = "' + SHA_UPPER + '"\n'
    )


def test_render_writes_all_four_fields_in_order() -> None:
    text = render_sync_map(
        [
            entry(
                "maps/a.vpk",
                dest="left4dead2/addons/renamed.vpk",
                sync=False,
                sha256=SHA,
            )
        ],
        include_header=False,
    )
    assert text == (
        "[[files]]\n"
        'key = "maps/a.vpk"\n'
        'dest = "left4dead2/addons/renamed.vpk"\n'
        "sync = false\n"
        f'sha256 = "{SHA}"\n'
    )


def test_render_blank_line_between_blocks_and_single_trailing_lf() -> None:
    text = render_sync_map(
        [entry("maps/a.vpk"), entry("maps/b.vpk")], include_header=False
    )
    assert text.count("[[files]]") == 2
    assert "\n\n[[files]]" in text
    assert text.endswith("\n")
    assert not text.endswith("\n\n")
    assert "\r" not in text


def test_render_header() -> None:
    text = render_sync_map([entry("maps/a.vpk")])
    assert text.startswith(HEADER)
    assert "0.1.0" in HEADER
    assert render_sync_map([entry("maps/a.vpk")], include_header=False).startswith(
        "[[files]]"
    )


def test_render_sorts_by_effective_dest_then_key() -> None:
    entries = [
        entry("maps/z.vpk", dest="left4dead2/addons/aaa.vpk"),
        entry("maps/a.vpk", dest="left4dead2/addons/zzz.vpk"),
        entry("maps/m.vpk"),
    ]
    text = render_sync_map(entries, include_header=False)
    order = [
        line.split(" = ")[1].strip('"')
        for line in text.splitlines()
        if line.startswith("key = ")
    ]
    assert order == ["maps/z.vpk", "maps/m.vpk", "maps/a.vpk"]


def test_render_empty_is_empty_string() -> None:
    assert render_sync_map([]) == ""


def test_render_canonicalizes_directory_form_to_omission() -> None:
    entry_ = MapEntry(
        profile_id=1, key="maps/another_map.vpk", dest="left4dead2/addons/"
    )
    files, issues = parse_sync_map(
        render_sync_map([entry_], include_header=False)
    )
    assert issues == ()
    assert files == [SyncMapFile(key="maps/another_map.vpk")]
    assert "dest" not in render_sync_map([entry_], include_header=False)


def test_render_percent_decoded_key_basename_is_omitted() -> None:
    text = render_sync_map([entry("maps/a%20b.vpk")], include_header=False)
    assert "dest" not in text


def test_render_raises_for_invalid_dest() -> None:
    with pytest.raises(ValidationFailure) as excinfo:
        render_sync_map([entry("maps/a.vpk", dest="/absolute.vpk")])
    assert "DEST_ABSOLUTE" in codes(excinfo.value.issues)


def test_render_accepts_sync_map_file_rows() -> None:
    text = render_sync_map(
        [SyncMapFile(key="maps/a.vpk", dest=None, sync=False, sha256=None)],
        include_header=False,
    )
    assert text == '[[files]]\nkey = "maps/a.vpk"\nsync = false\n'


# --- parse: happy paths -----------------------------------------------------


def test_parse_sample_document() -> None:
    document = """\
# sync_map.toml
[[files]]
key = "maps/c1m1_hotel.vpk"
dest = "left4dead2/addons/c1m1_hotel.vpk"
sync = true
# sha256 = "..."
[[files]]
key = "maps/stu_campus_08.vpk"

[[files]]
key = "maps/original_name.vpk"
dest = "left4dead2/addons/display_name.vpk"
"""

    files, issues = parse_sync_map(document)
    assert issues == ()
    assert [f.key for f in files] == [
        "maps/c1m1_hotel.vpk",
        "maps/stu_campus_08.vpk",
        "maps/original_name.vpk",
    ]
    assert files[0].dest == "left4dead2/addons/c1m1_hotel.vpk"
    assert files[0].sync is True
    assert files[0].sha256 is None
    assert files[1].dest is None


def test_parse_bytes_and_crlf() -> None:
    raw = b'[[files]]\r\nkey = "maps/a.vpk"\r\nsync = false\r\n'
    files, issues = parse_sync_map(raw)
    assert issues == ()
    assert files == [SyncMapFile(key="maps/a.vpk", sync=False)]


def test_parse_quoted_keys_and_escapes() -> None:
    document = (
        '[[files]]\n'
        '"key" = "maps/a\\u0020b.vpk"\n'
        "dest = 'left4dead2/addons/a b.vpk'\n"
        '"sync" = false\n'
    )
    files, issues = parse_sync_map(document)
    assert issues == ()
    assert files[0].key == "maps/a b.vpk"
    assert files[0].dest == "left4dead2/addons/a b.vpk"
    assert files[0].sync is False


def test_parse_empty_dest_means_omitted() -> None:
    files, issues = parse_sync_map('[[files]]\nkey = "maps/a.vpk"\ndest = ""\n')
    assert issues == ()
    assert files[0].dest is None


def test_parse_uppercase_sha256_is_normalized_with_warning() -> None:
    files, issues = parse_sync_map(
        f'[[files]]\nkey = "maps/a.vpk"\nsha256 = "{SHA_UPPER}"\n'
    )
    assert files[0].sha256 == SHA
    warning = only(issues, "SHA256_NORMALIZED")
    assert warning.severity is Severity.WARNING


def test_parse_directory_dest_is_preserved_raw() -> None:
    files, issues = parse_sync_map(
        '[[files]]\nkey = "maps/a.vpk"\ndest = "left4dead2/addons/"\n'
    )
    assert issues == ()
    assert files[0].dest == "left4dead2/addons/"


def test_parse_trims_storage_edge_whitespace() -> None:
    files, issues = parse_sync_map(
        '[[files]]\nkey = " maps/a.vpk "\ndest = " left4dead2/addons/a.vpk "\n'
    )
    assert issues == ()
    assert files[0].key == "maps/a.vpk"
    assert files[0].dest == "left4dead2/addons/a.vpk"


# --- parse: semantic issues -------------------------------------------------


def test_parse_missing_files() -> None:
    files, issues = parse_sync_map("# only a comment\n")
    assert files == []
    issue = only(issues, "IMPORT_MISSING_FILES")
    assert issue.severity is Severity.ERROR
    assert message_key_for(issue.code) == "validation.import.missing_files"


def test_parse_missing_key_reports_index_and_line() -> None:
    files, issues = parse_sync_map(
        '[[files]]\nkey = "maps/a.vpk"\n[[files]]\ndest = "x.vpk"\n'
    )
    assert [f.key for f in files] == ["maps/a.vpk"]
    issue = only(issues, "IMPORT_MISSING_KEY")
    assert issue.params == {"index": 2, "line": 3}


def test_parse_unknown_field_is_a_warning_and_entry_is_kept() -> None:
    files, issues = parse_sync_map(
        '[[files]]\nkey = "maps/a.vpk"\nlocal_path = "C:/x/a.vpk"\n'
    )
    assert [f.key for f in files] == ["maps/a.vpk"]
    issue = only(issues, "IMPORT_UNKNOWN_FIELD")
    assert issue.severity is Severity.WARNING
    assert issue.params == {"field": "local_path", "index": 1}


def test_parse_unknown_field_with_non_string_value_keeps_entry() -> None:
    # Unknown fields are simply dropped (§11); only the four known fields have
    # a schema, so a boolean/array there must not skip the entry.
    document = '[[files]]\nkey = "maps/a.vpk"\nlocal = true\nother = [1, 2]\n'
    files, issues = parse_sync_map(document)
    assert [f.key for f in files] == ["maps/a.vpk"]
    assert "IMPORT_ENTRY_SKIPPED" not in codes(issues)
    assert {
        issue.params["field"]
        for issue in issues
        if issue.code == "IMPORT_UNKNOWN_FIELD"
    } == {"local", "other"}


def test_parse_legacy_field_is_info_and_remapped(monkeypatch) -> None:
    monkeypatch.setitem(sync_map_codec.LEGACY_FIELD_MAP, "local_file", "dest")
    files, issues = parse_sync_map(
        '[[files]]\nkey = "maps/a.vpk"\nlocal_file = "left4dead2/addons/a.vpk"\n'
    )
    assert files[0].dest == "left4dead2/addons/a.vpk"
    issue = only(issues, "IMPORT_LEGACY_FIELD")
    assert issue.severity is Severity.INFO
    assert issue.params == {"field": "local_file", "index": 1}
    assert "IMPORT_UNKNOWN_FIELD" not in codes(issues)


def test_parse_unknown_table_and_top_level_keys_are_warned_and_ignored() -> None:
    document = (
        'top = "level"\n'
        "[other]\n"
        'x = 1\n'
        "[[files]]\n"
        'key = "maps/a.vpk"\n'
    )
    files, issues = parse_sync_map(document)
    assert [f.key for f in files] == ["maps/a.vpk"]
    unknown = [issue for issue in issues if issue.code == "IMPORT_UNKNOWN_FIELD"]
    assert {issue.params["field"] for issue in unknown} == {"top", "other", "x"}


def test_parse_single_table_files_is_not_an_array_of_tables() -> None:
    files, issues = parse_sync_map('[files]\nkey = "maps/a.vpk"\n')
    assert files == []
    assert "IMPORT_MISSING_FILES" in codes(issues)
    assert "IMPORT_UNKNOWN_FIELD" in codes(issues)


@pytest.mark.parametrize(
    ("field", "value"),
    [("key", "1"), ("dest", "1"), ("sync", '"true"'), ("sha256", "1")],
)
def test_parse_known_field_type_mismatch_skips_entry(field: str, value: str) -> None:
    lines = ["[[files]]"]
    if field != "key":
        lines.append('key = "maps/a.vpk"')
    lines.append(f"{field} = {value}")
    document = "\n".join(lines) + "\n"
    files, issues = parse_sync_map(document)
    assert files == []
    issue = only(issues, "IMPORT_ENTRY_SKIPPED")
    assert issue.severity is Severity.ERROR
    assert issue.params["index"] == 1
    assert issue.params["code"] == TYPE_MISMATCH


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("key", '""', "KEY_EMPTY"),
        ("dest", '"/absolute.vpk"', "DEST_ABSOLUTE"),
        ("sha256", '"zz"', "SHA256_INVALID_FORMAT"),
    ],
)
def test_parse_invalid_field_skips_entry_with_underlying_code(
    field: str, value: str, expected: str
) -> None:
    lines = ["[[files]]"]
    if field != "key":
        lines.append('key = "maps/a.vpk"')
    lines.append(f"{field} = {value}")
    document = "\n".join(lines) + "\n"
    files, issues = parse_sync_map(document)
    assert files == []
    issue = only(issues, "IMPORT_ENTRY_SKIPPED")
    assert issue.params["code"] == expected


def test_parse_error_entry_does_not_block_valid_ones() -> None:
    document = (
        '[[files]]\nkey = ""\n'
        "[[files]]\n"
        'key = "maps/ok.vpk"\n'
    )
    files, issues = parse_sync_map(document)
    assert [f.key for f in files] == ["maps/ok.vpk"]
    assert "IMPORT_ENTRY_SKIPPED" in codes(issues)


# --- parse: duplicate dest --------------------------------------------------


def test_parse_duplicate_dest_is_an_import_warning() -> None:
    document = (
        '[[files]]\nkey = "maps/a.vpk"\ndest = "left4dead2/addons/same.vpk"\n'
        '[[files]]\nkey = "maps/b.vpk"\ndest = "left4dead2/addons/same.vpk"\n'
    )
    files, issues = parse_sync_map(document)
    assert len(files) == 2
    issue = only(issues, "IMPORT_DUPLICATE_DEST")
    assert issue.severity is Severity.WARNING
    assert issue.params == {"dest": "left4dead2/addons/same.vpk", "indexes": "1,2"}


def test_parse_duplicate_dest_ignores_disabled_entries() -> None:
    document = (
        '[[files]]\nkey = "maps/a.vpk"\ndest = "left4dead2/addons/same.vpk"\n'
        '[[files]]\nkey = "maps/b.vpk"\ndest = "left4dead2/addons/same.vpk"\n'
        "sync = false\n"
    )
    _, issues = parse_sync_map(document)
    assert "IMPORT_DUPLICATE_DEST" not in codes(issues)


# --- parse: syntax errors ---------------------------------------------------


@pytest.mark.parametrize(
    "document",
    [
        '[[files]]\nkey = "maps/a.vpk\n',  # unterminated string
        '[[files]]\nkey = "maps/\\q.vpk"\n',  # invalid escape
        '[[files]]\nkey = "maps/a.vpk" trailing\n',  # trailing junk
        "[[files]\nkey = 1\n",  # unterminated header
        '[[files]]\nkey = "maps/a.vpk"\nkey = "maps/b.vpk"\n',  # duplicate key
        "[[files]]\nkey\n",  # missing '='
        '[[files]]\nkey = """maps/a.vpk"""\n',  # multi-line string
        '[[files]]\nkey = "a\\uZZZZ"\n',  # bad unicode escape
        "[[files]]\n= 1\n",  # missing key name
        "[[files]]\nkey =\n",  # missing value
        '[[files]]X\nkey = "a"\n',  # junk after header
    ],
)
def test_parse_syntax_errors_carry_line_and_column(document: str) -> None:
    with pytest.raises(SyncMapSyntaxError) as excinfo:
        parse_sync_map(document)
    error = excinfo.value
    assert error.line >= 1
    assert error.column >= 1
    assert error.code == "IMPORT_SYNTAX_ERROR"
    assert error.params == {"line": error.line, "column": error.column}


def test_parse_bom_is_a_syntax_error() -> None:
    with pytest.raises(SyncMapSyntaxError) as excinfo:
        parse_sync_map('\ufeff[[files]]\nkey = "maps/a.vpk"\n')
    assert excinfo.value.params == {"line": 1, "column": 1}


def test_parse_invalid_utf8_bytes_is_a_syntax_error() -> None:
    with pytest.raises(SyncMapSyntaxError) as excinfo:
        parse_sync_map(b"[[files]]\nkey = \xff\n")
    assert excinfo.value.line == 2


def test_parse_lone_carriage_return_is_a_syntax_error() -> None:
    with pytest.raises(SyncMapSyntaxError) as excinfo:
        parse_sync_map('[[files]]\rkey = "a"\n')
    assert excinfo.value.line == 1


def test_syntax_error_has_stable_code_and_key() -> None:
    with pytest.raises(SyncMapSyntaxError) as excinfo:
        parse_sync_map("[[files]\n")
    assert excinfo.value.code == "IMPORT_SYNTAX_ERROR"
    assert excinfo.value.message_key == "validation.import.syntax_error"


# --- round-trip -------------------------------------------------------------


ROUND_TRIP_ENTRIES = [
    MapEntry(profile_id=1, key="maps/c1m1_hotel.vpk", sha256=SHA),
    MapEntry(profile_id=1, key="maps/stu_campus_08.vpk", sync=False),
    MapEntry(
        profile_id=1,
        key="maps/original_name.vpk",
        dest="left4dead2/addons/display_name.vpk",
    ),
    MapEntry(profile_id=1, key="materials/x/y.vmt", dest="left4dead2/materials/"),
    MapEntry(profile_id=1, key="地图/说明.vpk", sha256=SHA),
]


def test_round_trip_parse_render_is_stable() -> None:
    text = render_sync_map(ROUND_TRIP_ENTRIES)
    files, issues = parse_sync_map(text)
    assert issues == ()
    assert render_sync_map(files) == text


def test_round_trip_preserves_semantics() -> None:
    text = render_sync_map(ROUND_TRIP_ENTRIES)
    files, _ = parse_sync_map(text)
    rendered = render_sync_map(files, include_header=False)
    parsed_again, issues = parse_sync_map(rendered)
    assert issues == ()
    expected = sorted(
        ((str(f.key), f.dest, f.sync, f.sha256) for f in files), key=repr
    )
    actual = sorted(
        ((str(f.key), f.dest, f.sync, f.sha256) for f in parsed_again), key=repr
    )
    assert actual == expected


def test_round_trip_escapes() -> None:
    # Quotes and non-ASCII are legal in keys; they survive a render/parse cycle.
    rows = [
        SyncMapFile(key='maps/a"b.vpk', dest="left4dead2/addons/x.vpk"),
        SyncMapFile(key="地图/说明.vpk", dest="left4dead2/addons/y.vpk"),
    ]
    text = render_sync_map(rows)
    files, issues = parse_sync_map(text)
    assert issues == ()
    assert [f.key for f in files] == [r.key for r in rows]


# --- purity gate ------------------------------------------------------------


def test_codec_has_no_io_imports() -> None:
    source = pathlib.Path(sync_map_codec.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            imported.add(node.module.split(".")[0])
    forbidden = {
        "os",
        "pathlib",
        "tomllib",
        "tomlkit",
        "sqlite3",
        "boto3",
        "botocore",
        "PySide6",
    }
    assert imported & forbidden == set()
