"""Issues, report aggregation, JSON/text rendering, exit codes."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Iterable

__version__ = "0.1.0"

SCHEMA_VERSION = 1


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


SEVERITY_ORDER: dict[Severity, int] = {
    Severity.ERROR: 0,
    Severity.WARNING: 1,
    Severity.INFO: 2,
}


@dataclass(frozen=True, slots=True)
class Issue:
    """One stable, machine-readable finding.

    ``code`` is part of the public contract (CI configs match on it);
    ``severity`` is one of error/warning/info.
    """

    code: str
    severity: Severity
    subject: str
    message: str
    hint: str = ""

    def sort_key(self) -> tuple[int, str, str, str, str]:
        return (
            SEVERITY_ORDER[self.severity],
            self.code,
            self.subject,
            self.message,
            self.hint,
        )


def issue(
    code: str,
    severity: Severity,
    subject: str,
    message: str,
    hint: str = "",
) -> Issue:
    return Issue(
        code=code,
        severity=severity,
        subject=subject,
        message=message,
        hint=hint,
    )


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)
    suppressed: list[Issue] = field(default_factory=list)

    def add(self, item: Issue) -> None:
        self.issues.append(item)

    def extend(self, items: Iterable[Issue]) -> None:
        self.issues.extend(items)

    def sorted_issues(self) -> list[Issue]:
        return sorted(self.issues, key=Issue.sort_key)

    def counts(self) -> dict[str, int]:
        counts = {severity.value: 0 for severity in Severity}
        for item in self.issues:
            counts[item.severity.value] += 1
        counts["total"] = len(self.issues)
        return counts

    def has(self, severity: Severity) -> bool:
        return any(item.severity == severity for item in self.issues)

    def filtered(self, ignore_codes: Iterable[str]) -> "Report":
        ignored = {code for code in ignore_codes if code}
        if not ignored:
            return self
        kept: list[Issue] = []
        suppressed: list[Issue] = list(self.suppressed)
        for item in self.issues:
            if item.code in ignored:
                suppressed.append(item)
            else:
                kept.append(item)
        return Report(issues=kept, suppressed=suppressed)

    def render_text(self) -> str:
        lines: list[str] = []
        groups = (
            (Severity.ERROR, "error"),
            (Severity.WARNING, "warning"),
            (Severity.INFO, "info"),
        )
        for severity, label in groups:
            items = [item for item in self.sorted_issues() if item.severity == severity]
            if not items:
                continue
            lines.append(f"{label} ({len(items)})")
            for item in items:
                line = f"  {item.code} {item.subject}: {item.message}"
                if item.hint:
                    line += f" (hint: {item.hint})"
                lines.append(line)
        if not self.issues:
            lines.append("no issues found")
        counts = self.counts()
        lines.append(
            "summary: {errors} errors, {warnings} warnings, {infos} infos".format(
                errors=counts["error"],
                warnings=counts["warning"],
                infos=counts["info"],
            )
        )
        return "\n".join(lines)

    def to_dict(self, *, generated_at: str | None = None) -> dict[str, object]:
        counts = self.counts()
        return {
            "schema_version": SCHEMA_VERSION,
            "tool_version": __version__,
            "generated_at": generated_at or _utc_now(),
            "summary": {
                "error": counts["error"],
                "warning": counts["warning"],
                "info": counts["info"],
                "total": counts["total"],
            },
            "issues": [
                {
                    "code": item.code,
                    "severity": item.severity.value,
                    "subject": item.subject,
                    "message": item.message,
                    "hint": item.hint,
                }
                for item in self.sorted_issues()
            ],
        }

    def to_json(self, *, generated_at: str | None = None) -> str:
        return json.dumps(
            self.to_dict(generated_at=generated_at),
            ensure_ascii=False,
            indent=2,
        )

    def write_json(self, path: str | Path, *, generated_at: str | None = None) -> Path:
        target = Path(path)
        if target.parent and not target.parent.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(self.to_json(generated_at=generated_at) + "\n", encoding="utf-8")
        return target

    def exit_code(self, fail_on: str = "error") -> int:
        counts = self.counts()
        if fail_on == "none":
            return 0
        if fail_on == "info":
            return 1 if counts["total"] else 0
        if fail_on == "warning":
            return 1 if counts["error"] or counts["warning"] else 0
        return 1 if counts["error"] else 0


def _utc_now() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )
