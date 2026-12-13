from __future__ import annotations

import json
from pathlib import Path

import pytest

from gui_recon.cli import main


def test_generic_backend_example_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check", "--module", "examples.generic_order.app"]) == 0
    output = capsys.readouterr().out
    assert "summary: 0 errors" in output


def test_publisher_gui_example_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check", "--module", "examples.publisher_entry_upload.app"]) == 0
    assert "summary: 0 errors" in capsys.readouterr().out


def test_broken_example_exits_one(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check", "--module", "examples.publisher_entry_upload.broken"]) == 1
    output = capsys.readouterr().out
    assert "summary: " in output
    assert "CRUD_MISSING_OP entity:BucketProfile/U:" in output
    assert "LINK_UNREACHABLE" in output


def test_fail_on_none_clears_the_exit_code(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(
            [
                "check",
                "--module",
                "examples.publisher_entry_upload.broken",
                "--fail-on",
                "none",
            ]
        )
        == 0
    )
    capsys.readouterr()


def test_fail_on_warning_fails_on_warnings(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert (
        main(
            [
                "check",
                "--module",
                "examples.generic_order.app",
                "--fail-on",
                "warning",
            ]
        )
        == 0
    )
    capsys.readouterr()


def test_json_report_contains_stable_schema(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "report.json"
    code = main(
        [
            "check",
            "--module",
            "examples.publisher_entry_upload.broken",
            "--json",
            str(target),
        ]
    )
    capsys.readouterr()
    assert code == 1
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["tool_version"]
    assert data["generated_at"].endswith("Z")
    assert data["summary"]["total"] == len(data["issues"])
    codes = {item["code"] for item in data["issues"]}
    assert {
        "FSM_UNREACHABLE_STATE",
        "CRUD_MISSING_OP",
        "NAME_DUPLICATE",
        "REUSE_OVERLAP",
        "REUSE_DUPLICATE",
        "LINK_UNREACHABLE",
        "LINK_UNKNOWN_FSM",
    } <= codes
    assert all(
        set(item) == {"code", "severity", "subject", "message", "hint"}
        for item in data["issues"]
    )
    # Errors are listed before warnings, warnings before infos.
    rank = {"error": 0, "warning": 1, "info": 2}
    severities = [rank[item["severity"]] for item in data["issues"]]
    assert severities == sorted(severities)


def test_ignore_code_hides_issue(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "report.json"
    code = main(
        [
            "check",
            "--module",
            "examples.publisher_entry_upload.broken",
            "--ignore-code",
            "LINK_UNREACHABLE",
            "--json",
            str(target),
        ]
    )
    output = capsys.readouterr().out
    assert code == 1
    assert "LINK_UNREACHABLE" not in output
    codes = {item["code"] for item in json.loads(target.read_text())["issues"]}
    assert "LINK_UNREACHABLE" not in codes


def test_config_file_supplies_modules_and_ignore(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "recon.toml"
    config.write_text(
        """
[recon]
modules = ["examples.publisher_entry_upload.broken"]
fail_on = "error"
z3_timeout_ms = 2000

[recon.ignore]
codes = ["LINK_UNREACHABLE", "NAME_SIMILAR"]
""",
        encoding="utf-8",
    )
    assert main(["check", "--config", str(config)]) == 1
    output = capsys.readouterr().out
    assert "LINK_UNREACHABLE" not in output
    assert "NAME_SIMILAR" not in output
    assert "CRUD_MISSING_OP" in output


def test_cli_module_flag_overrides_config_modules(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "recon.toml"
    config.write_text(
        '[recon]\nmodules = ["examples.publisher_entry_upload.broken"]\n',
        encoding="utf-8",
    )
    assert (
        main(
            [
                "check",
                "--config",
                str(config),
                "--module",
                "examples.generic_order.app",
            ]
        )
        == 0
    )
    capsys.readouterr()


def test_list_annotations_prints_registry(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(
            [
                "check",
                "--module",
                "examples.generic_order.app",
                "--list-annotations",
            ]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "entities (1): Order" in output
    assert "components (1): orders [service]" in output
    assert "fsms (2):" in output
    assert "links (1): payment.capture -> order.ship" in output


def test_missing_modules_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["check"]) == 2
    assert "no modules to collect" in capsys.readouterr().err


def test_unimportable_module_is_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["check", "--module", "definitely_not_a_module_xyz"]) == 2
    assert "cannot collect" in capsys.readouterr().err


def test_invalid_config_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "bad.toml"
    config.write_text("[recon\nmodules = 1\n", encoding="utf-8")
    assert main(["check", "--config", str(config)]) == 2
    assert "invalid TOML" in capsys.readouterr().err


def test_invalid_config_type_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config = tmp_path / "bad.toml"
    config.write_text('[recon]\nmodules = "not-a-list"\n', encoding="utf-8")
    assert main(["check", "--config", str(config)]) == 2
    assert "list of strings" in capsys.readouterr().err


def test_zero_z3_timeout_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        main(
            [
                "check",
                "--module",
                "examples.generic_order.app",
                "--z3-timeout-ms",
                "0",
            ]
        )
        == 2
    )
    assert "must be positive" in capsys.readouterr().err
