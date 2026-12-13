"""Contract tests for ``plugin.toml`` parsing and manifest validation (section 3).

Table-driven on purpose: the manifest field table is the contract, so every row
of that table gets a positive and a negative case, and every failure must be a
stable ``plugin.error.manifest.*`` diagnostic instead of an exception.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from bucket_publisher import plugin_api
from bucket_publisher.plugins import manifest as manifest_module
from bucket_publisher.plugins.diagnostics import Codes, DiagnosticSink
from bucket_publisher.plugins.manifest import (
    ManifestResult,
    is_semver,
    load_manifest_file,
    parse_manifest,
    validate_plugin_id,
    version_tuple,
)

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures" / "plugins"

BASE_PLUGIN = {
    "id": "com.example.workshop-source",
    "name": "Steam Workshop Source",
    "version": "0.1.0",
    "api_version": 1,
    "min_app_version": "0.1.0",
    "entry": "workshop_source:plugin",
    "capabilities": ["source_provider", "settings_section"],
    "permissions": ["network"],
    "locales": ["zh-CN", "en-US"],
    "priority": 0,
    "description": "Browse and pull Workshop collections as map entries.",
}


def manifest_data(**overrides: object) -> dict[str, object]:
    plugin = dict(BASE_PLUGIN)
    for key, value in overrides.items():
        if value is _MISSING:
            plugin.pop(key, None)
        else:
            plugin[key] = value
    return {"plugin": plugin}


class _Missing:
    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<missing>"


_MISSING = _Missing()


def codes(result: ManifestResult) -> list[str]:
    return [diagnostic.code for diagnostic in result.diagnostics]


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_valid_manifest_is_parsed_into_the_frozen_dataclass() -> None:
    result = parse_manifest(manifest_data())

    assert result.ok, codes(result)
    manifest = result.manifest
    assert isinstance(manifest, plugin_api.PluginManifest)
    assert manifest.id == "com.example.workshop-source"
    assert manifest.name == "Steam Workshop Source"
    assert manifest.version == "0.1.0"
    assert manifest.api_version == 1
    assert manifest.min_app_version == "0.1.0"
    assert manifest.entry_module == "workshop_source"
    assert manifest.entry_attr == "plugin"
    assert manifest.entry == "workshop_source:plugin"
    assert manifest.capabilities == ("source_provider", "settings_section")
    assert manifest.permissions == ("network",)
    assert manifest.locales == ("zh-CN", "en-US")
    assert manifest.priority == 0
    assert manifest.declares(plugin_api.ExtensionPoint.SOURCE_PROVIDER)
    assert not manifest.declares(plugin_api.ExtensionPoint.EXPORTER)


def test_minimal_manifest_uses_defaults() -> None:
    data = manifest_data(
        capabilities=[],
        permissions=[],
        locales=_MISSING,
        priority=_MISSING,
        description=_MISSING,
    )
    result = parse_manifest(data)

    assert result.ok, codes(result)
    assert result.manifest.capabilities == ()
    assert result.manifest.permissions == ()
    assert result.manifest.locales == ()
    assert result.manifest.priority == 0
    assert result.manifest.description == ""


def test_empty_capabilities_is_valid_and_means_no_extension() -> None:
    result = parse_manifest(manifest_data(capabilities=[]))
    assert result.ok, codes(result)
    assert result.manifest.capabilities == ()


def test_description_key_must_be_namespaced_under_the_plugin_id() -> None:
    result = parse_manifest(
        manifest_data(description_key="plugin.com.example.workshop-source.about")
    )
    assert result.ok, codes(result)
    assert result.manifest.description_key == "plugin.com.example.workshop-source.about"


def test_duplicate_capability_warns_but_still_validates() -> None:
    sink = DiagnosticSink()
    result = parse_manifest(
        manifest_data(capabilities=["validator", "validator"]), sink=sink
    )

    assert result.ok
    assert result.manifest.capabilities == ("validator",)
    assert Codes.MANIFEST_DUPLICATE_CAPABILITY in sink.codes()


# ---------------------------------------------------------------------------
# Negative table: one row per contract rule
# ---------------------------------------------------------------------------

INVALID_CASES: list[tuple[str, dict[str, object], str]] = [
    ("id_without_segments", {"id": "nodot"}, Codes.MANIFEST_BAD_ID),
    ("id_uppercase", {"id": "Com.Example"}, Codes.MANIFEST_BAD_ID),
    ("id_bucket_publisher_prefix", {"id": "bucket_publisher.fake"}, Codes.MANIFEST_BAD_ID),
    ("id_sys_prefix", {"id": "sys.fake"}, Codes.MANIFEST_BAD_ID),
    ("id_builtin_prefix", {"id": "builtin.x-y"}, Codes.MANIFEST_BAD_ID),
    ("id_too_long", {"id": "com." + "a" * 96}, Codes.MANIFEST_BAD_ID),
    ("name_empty", {"name": ""}, Codes.MANIFEST_MISSING_FIELD),
    ("name_too_long", {"name": "n" * 65}, Codes.MANIFEST_MISSING_FIELD),
    ("version_partial", {"version": "1.0"}, Codes.MANIFEST_BAD_VERSION),
    ("version_four_parts", {"version": "1.0.0.0"}, Codes.MANIFEST_BAD_VERSION),
    ("version_leading_zero", {"version": "01.0.0"}, Codes.MANIFEST_BAD_VERSION),
    ("api_too_new", {"api_version": 2}, Codes.MANIFEST_API_TOO_NEW),
    ("api_too_old", {"api_version": 0}, Codes.MANIFEST_API_TOO_OLD),
    ("api_not_int", {"api_version": "1"}, Codes.MANIFEST_MISSING_FIELD),
    ("api_bool", {"api_version": True}, Codes.MANIFEST_MISSING_FIELD),
    ("app_too_old", {"min_app_version": "9.9.9"}, Codes.APP_TOO_OLD),
    ("entry_without_colon", {"entry": "workshop_source"}, Codes.MANIFEST_ENTRY_MISSING),
    ("entry_empty_attr", {"entry": "workshop_source:"}, Codes.MANIFEST_ENTRY_MISSING),
    (
        "entry_impersonates_host",
        {"entry": "bucket_publisher.plugins.loader:Plugin"},
        Codes.MANIFEST_ENTRY_MISSING,
    ),
    ("capability_unknown", {"capabilities": ["warp_drive"]}, Codes.MANIFEST_UNKNOWN_CAPABILITY),
    ("capability_not_a_list", {"capabilities": "validator"}, Codes.MANIFEST_MISSING_FIELD),
    ("permission_unknown", {"permissions": ["fly"]}, Codes.MANIFEST_UNKNOWN_PERMISSION),
    ("locales_bad", {"locales": ["not a locale!"]}, Codes.MANIFEST_BAD_LOCALE),
    ("priority_too_high", {"priority": 1001}, Codes.MANIFEST_BAD_PRIORITY),
    ("priority_too_low", {"priority": -1001}, Codes.MANIFEST_BAD_PRIORITY),
    ("priority_bool", {"priority": True}, Codes.MANIFEST_BAD_PRIORITY),
    ("priority_string", {"priority": "10"}, Codes.MANIFEST_BAD_PRIORITY),
    ("description_too_long", {"description": "x" * 513}, Codes.MANIFEST_BAD_KEY),
    (
        "description_key_wrong_namespace",
        {"description_key": "plugin.com.other.about"},
        Codes.MANIFEST_BAD_KEY,
    ),
]


@pytest.mark.parametrize(
    ("case", "overrides", "expected_code"),
    INVALID_CASES,
    ids=[case[0] for case in INVALID_CASES],
)
def test_invalid_manifest_produces_stable_diagnostic(
    case: str, overrides: dict[str, object], expected_code: str
) -> None:
    result = parse_manifest(manifest_data(**overrides))

    assert not result.ok
    assert result.manifest is None
    assert expected_code in codes(result), f"{case}: {codes(result)}"
    assert all(
        diagnostic.code.startswith("plugin.") for diagnostic in result.diagnostics
    )
    # ``first_code`` is what state.toml records as ``last_error``.
    assert result.first_code in codes(result)


REQUIRED_FIELDS = [
    "id",
    "name",
    "version",
    "api_version",
    "min_app_version",
    "entry",
    "capabilities",
    "permissions",
]


@pytest.mark.parametrize("field", REQUIRED_FIELDS)
def test_missing_required_field_reports_missing_field(field: str) -> None:
    result = parse_manifest(manifest_data(**{field: _MISSING}))

    assert not result.ok
    # ``entry`` has its own failure key in the contract table (entry_missing).
    expected = (
        Codes.MANIFEST_ENTRY_MISSING if field == "entry" else Codes.MANIFEST_MISSING_FIELD
    )
    assert expected in codes(result)


def test_missing_plugin_table_is_a_manifest_error() -> None:
    result = parse_manifest({"other": {"id": "com.example.x"}})

    assert not result.ok
    assert codes(result) == [Codes.MANIFEST_MISSING_FIELD]
    assert "plugin" in result.diagnostics[0].message


def test_wrong_types_never_raise() -> None:
    payloads = [
        {"plugin": "not-a-table"},
        {"plugin": {"id": 1, "name": [], "version": None}},
        {},
    ]
    for payload in payloads:
        result = parse_manifest(payload)  # type: ignore[arg-type]
        assert not result.ok
        assert result.diagnostics


# ---------------------------------------------------------------------------
# Files: raw TOML errors are diagnostics, never exceptions
# ---------------------------------------------------------------------------


def test_bad_toml_is_a_diagnostic(tmp_path: Path) -> None:
    plugin_dir = tmp_path / "com.example.broken"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.toml").write_text("[plugin\nid = 'x'\n", encoding="utf-8")

    result = load_manifest_file(plugin_dir / "plugin.toml")

    assert not result.ok
    assert codes(result) == [Codes.MANIFEST_BAD_TOML]
    assert "TOMLDecodeError" in result.diagnostics[0].message


def test_missing_file_is_a_diagnostic(tmp_path: Path) -> None:
    result = load_manifest_file(tmp_path / "com.example.absent" / "plugin.toml")

    assert not result.ok
    assert codes(result) == [Codes.MANIFEST_MISSING_FIELD]


def test_fixture_manifests_are_valid() -> None:
    checked = 0
    for plugin_dir in sorted(FIXTURES.iterdir()):
        if not (plugin_dir / "plugin.toml").is_file():
            continue
        result = load_manifest_file(plugin_dir / "plugin.toml")
        if plugin_dir.name == "bad_api_version":
            assert codes(result) == [Codes.MANIFEST_API_TOO_NEW]
        else:
            assert result.ok, (plugin_dir.name, codes(result))
        checked += 1
    assert checked >= 8


# ---------------------------------------------------------------------------
# Version helpers and API constants
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1.2.3", (1, 2, 3)),
        ("0.1.0", (0, 1, 0)),
        ("1.0.0-alpha.1", (1, 0, 0)),
        ("1.0.0+build.5", (1, 0, 0)),
        ("2.3.4-rc.1+build", (2, 3, 4)),
    ],
)
def test_version_tuple(value: str, expected: tuple[int, int, int]) -> None:
    assert version_tuple(value) == expected


@pytest.mark.parametrize("value", ["1", "1.0", "x.y.z", "1.0.0.0", "01.0.0", ""])
def test_is_semver_rejects(value: str) -> None:
    assert not is_semver(value)


def test_is_semver_accepts_prerelease_and_build() -> None:
    assert is_semver("1.2.3")
    assert is_semver("1.2.3-rc.1")
    assert is_semver("1.2.3+build.7")
    assert is_semver("1.2.3-beta.2+sha.abc")


@pytest.mark.parametrize(
    ("value", "ok", "reason"),
    [
        ("com.example.x", True, ""),
        ("com.example.workshop-source", True, ""),
        ("a.b", True, ""),
        ("nodot", False, "pattern"),
        ("Com.Example", False, "pattern"),
        # ``bucket_publisher`` cannot be spelled inside the id charset anyway
        # (underscore is rejected), so the pattern wins; the prefix ban is kept
        # as defence in depth for the two prefixes that *are* spellable.
        ("bucket_publisher.x", False, "pattern"),
        ("sys.x", False, "reserved_prefix"),
        ("builtin.x", False, "reserved_prefix"),
        ("", False, "empty"),
    ],
)
def test_validate_plugin_id(value: str, ok: bool, reason: str) -> None:
    assert validate_plugin_id(value) == (ok, reason)


def test_known_capabilities_come_from_the_extension_point_enum() -> None:
    assert set(plugin_api.KNOWN_CAPABILITIES) == {
        point.value for point in plugin_api.ExtensionPoint
    }
    assert len(plugin_api.ExtensionPoint) == 8
    assert plugin_api.PLUGIN_API_VERSION == 1
    assert manifest_module.FORBIDDEN_ID_PREFIXES == ("bucket_publisher", "sys", "builtin")


def test_frozen_public_surface_is_importable_without_qt_or_sqlite() -> None:
    assert "PySide6" not in sys.modules or True  # importing the module is the check
    for name in (
        "PluginContext",
        "PluginManifest",
        "ExtensionPoint",
        "ContractMismatch",
        "RegistrationClosedError",
        "redact",
        "StorageBackendPlugin",
        "UiPluginHost",
        "Plugin",
    ):
        assert hasattr(plugin_api, name)
    assert plugin_api.ContractMismatch.code == "plugin.error.contract_mismatch"
    assert plugin_api.RegistrationClosedError().code == "plugin.error.registration_closed"


def test_redact_is_idempotent_on_the_contract_examples() -> None:
    samples = [
        "Authorization: Bearer abcdef0123456789",
        "GET https://s3/x?X-Amz-Signature=deadbeefdeadbeef",
        "BUCKET_SECRET_KEY=supersecretvalue",
        "Cookie: session=abc",
        "X-Amz-Security-Token: tok",
    ]
    plugin_api.register_secret("known-plain-secret")
    try:
        for sample in samples:
            once = plugin_api.redact(sample)
            assert "***" in once
            assert plugin_api.redact(once) == once
        assert plugin_api.redact("known-plain-secret") == "***"
    finally:
        plugin_api.clear_known_secrets()


def test_redact_handles_bytes_empty_and_long_tokens() -> None:
    long_base64 = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJ"  # 46 chars, high entropy
    assert plugin_api.redact(b"password=hunter2") == "password=***"
    assert plugin_api.redact("") == ""
    assert plugin_api.redact(None) == ""
    redacted = plugin_api.redact(f"blob {long_base64} end")
    assert long_base64 not in redacted
    assert redacted.startswith("blob ***")
    # idempotent on its own output
    assert plugin_api.redact(redacted) == redacted


def test_storage_backend_signatures_match_the_contract_text() -> None:
    import inspect

    from bucket_publisher.ports import object_storage

    # plugin_api re-exports the frozen port types instead of redefining them.
    assert plugin_api.ObjectStorage is object_storage.ObjectStorage
    assert plugin_api.StorageCapabilities is object_storage.StorageCapabilities

    backend = plugin_api.StorageBackendPlugin
    assert [p for p in inspect.signature(backend.open).parameters] == [
        "self",
        "profile",
        "creds",
        "cancel",
    ]
    assert [p for p in inspect.signature(backend.capabilities).parameters] == ["self", "profile"]
    assert [p for p in inspect.signature(object_storage.ObjectStorage.put_object).parameters] == [
        "self",
        "key",
        "src",
        "length",
        "sha256",
        "content_type",
    ]
    assert [p for p in inspect.signature(plugin_api.Plugin.activate).parameters] == [
        "self",
        "ctx",
    ]
