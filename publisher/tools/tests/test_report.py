from __future__ import annotations

import json
from pathlib import Path

from gui_recon.report import Issue, Report, Severity


def _issue(code: str, severity: Severity, subject: str = "s") -> Issue:
    return Issue(code=code, severity=severity, subject=subject, message="m")


def test_json_has_schema_version_and_stable_order() -> None:
    report = Report(
        issues=[
            _issue("Z_INFO", Severity.INFO),
            _issue("A_ERROR", Severity.ERROR),
            _issue("B_WARNING", Severity.WARNING),
            _issue("A_ERROR_2", Severity.ERROR),
        ]
    )
    data = report.to_dict(generated_at="2026-01-01T00:00:00Z")
    assert data["schema_version"] == 1
    assert data["tool_version"]
    assert data["generated_at"] == "2026-01-01T00:00:00Z"
    assert data["summary"] == {"error": 2, "warning": 1, "info": 1, "total": 4}
    assert [item["code"] for item in data["issues"]] == [
        "A_ERROR",
        "A_ERROR_2",
        "B_WARNING",
        "Z_INFO",
    ]
    assert set(data["issues"][0]) == {
        "code",
        "severity",
        "subject",
        "message",
        "hint",
    }


def test_filtered_report_moves_ignored_codes_aside() -> None:
    report = Report(
        issues=[
            _issue("KEEP", Severity.ERROR),
            _issue("DROP", Severity.WARNING),
        ]
    )
    filtered = report.filtered({"DROP"})
    assert [item.code for item in filtered.issues] == ["KEEP"]
    assert [item.code for item in filtered.suppressed] == ["DROP"]
    assert filtered.counts()["total"] == 1


def test_exit_codes_follow_fail_on() -> None:
    errors = Report(issues=[_issue("E", Severity.ERROR)])
    warnings = Report(issues=[_issue("W", Severity.WARNING)])
    infos = Report(issues=[_issue("I", Severity.INFO)])
    clean = Report()
    assert errors.exit_code("error") == 1
    assert errors.exit_code("warning") == 1
    assert warnings.exit_code("error") == 0
    assert warnings.exit_code("warning") == 1
    assert infos.exit_code("info") == 1
    assert infos.exit_code("none") == 0
    assert clean.exit_code("info") == 0


def test_text_output_groups_by_severity() -> None:
    report = Report(
        issues=[
            _issue("AN_ERROR", Severity.ERROR, "entity:Order/C"),
            _issue("A_WARNING", Severity.WARNING, "entity:Order/R"),
            _issue("AN_INFO", Severity.INFO, "entity:Order/U"),
        ]
    )
    text = report.render_text()
    lines = text.splitlines()
    assert lines[0] == "error (1)"
    assert lines[1] == "  AN_ERROR entity:Order/C: m"
    assert "warning (1)" in text
    assert "info (1)" in text
    assert text.endswith("summary: 1 errors, 1 warnings, 1 infos")


def test_write_json_creates_parents(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "report.json"
    written = Report(issues=[_issue("E", Severity.ERROR)]).write_json(
        target, generated_at="2026-01-01T00:00:00Z"
    )
    assert written == target
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["issues"][0]["code"] == "E"


def test_hint_is_rendered() -> None:
    report = Report(
        issues=[
            Issue(
                code="X",
                severity=Severity.WARNING,
                subject="s",
                message="m",
                hint="do this",
            )
        ]
    )
    assert "(hint: do this)" in report.render_text()
