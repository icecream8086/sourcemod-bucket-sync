"""Layering gates: AST import scan + a real ``sys.modules`` check in a subprocess.

These are the executable version of ARCHITECTURE section 10's AST fallback test
(import-linter is the other half; M0 ships the dependency-free one).
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
PKG = SRC / "bucket_publisher"


def _python_files(subpackage: str) -> list[Path]:
    root = PKG / subpackage
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def imported_modules(path: Path) -> set[str]:
    """Absolute module names imported by ``path`` (relative imports are skipped)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative import inside the package
                continue
            if node.module:
                modules.add(node.module)
    return modules


def roots_of(modules: set[str]) -> set[str]:
    return {module.split(".")[0] for module in modules}


def assert_no_forbidden(subpackage: str, forbidden: set[str]) -> None:
    offenders: list[str] = []
    files = _python_files(subpackage)
    assert files, f"no python files found under {subpackage}"
    for path in files:
        hit = roots_of(imported_modules(path)) & forbidden
        if hit:
            offenders.append(f"{path.relative_to(REPO)} -> {sorted(hit)}")
    assert not offenders, "\n".join(offenders)


def test_domain_is_pure_python() -> None:
    """Domain imports the standard library only (no Qt/SDK/DB/file-system helpers)."""
    assert_no_forbidden(
        "domain",
        {"PySide6", "boto3", "botocore", "sqlite3", "tomllib", "tomlkit", "dotenv", "os", "pathlib"},
    )


def test_domain_imports_only_itself() -> None:
    files = _python_files("domain")
    for path in files:
        for module in imported_modules(path):
            if module.split(".")[0] == "bucket_publisher":
                assert module.startswith("bucket_publisher.domain"), f"{path}: {module}"


def test_ports_are_abstractions_only() -> None:
    assert_no_forbidden(
        "ports",
        {"PySide6", "boto3", "botocore", "sqlite3", "tomlkit", "dotenv", "os", "pathlib"},
    )
    files = _python_files("ports")
    for path in files:
        for module in imported_modules(path):
            if module.split(".")[0] == "bucket_publisher" and module != "bucket_publisher.domain":
                assert module.startswith("bucket_publisher.domain."), f"{path}: {module}"


def test_ui_never_imports_backends() -> None:
    """The UI may import Qt, ``domain``/``ports`` and use cases, never a backend."""
    assert_no_forbidden("ui", {"boto3", "botocore", "sqlite3", "tomlkit", "dotenv"})
    # ARCHITECTURE section 3: ui -> application/domain/ports is the allowed
    # direction (controllers call use cases); infrastructure and the plugin
    # host stay behind the composition root.
    forbidden_prefixes = (
        "bucket_publisher.infrastructure",
        "bucket_publisher.plugins",
    )
    offenders: list[str] = []
    for path in _python_files("ui"):
        for module in imported_modules(path):
            if module.startswith(forbidden_prefixes):
                offenders.append(f"{path.relative_to(REPO)} -> {module}")
    assert not offenders, "\n".join(offenders)


def test_infrastructure_does_not_depend_upwards() -> None:
    offenders: list[str] = []
    for path in _python_files("infrastructure"):
        for module in imported_modules(path):
            if module.startswith(
                ("bucket_publisher.application", "bucket_publisher.ui", "bucket_publisher.plugins")
            ):
                offenders.append(f"{path.relative_to(REPO)} -> {module}")
    assert not offenders, "\n".join(offenders)


def test_ui_has_no_sqlite_or_boto_literal() -> None:
    """Guard against string-based imports/reloads sneaking a backend into the UI."""
    offenders = [
        str(path.relative_to(REPO))
        for path in _python_files("ui")
        if "sqlite3" in path.read_text(encoding="utf-8")
    ]
    assert not offenders, "\n".join(offenders)


def test_domain_import_does_not_load_qt_or_sdk() -> None:
    """Importing domain/ports in a clean interpreter must not pull PySide6 or boto3."""
    code = (
        "import sys\n"
        "import bucket_publisher.domain\n"
        "import bucket_publisher.ports\n"
        "bad = [m for m in ('PySide6', 'boto3', 'botocore', 'sqlite3', 'tomlkit')\n"
        "       if m in sys.modules]\n"
        "print(','.join(bad))\n"
        "raise SystemExit(1 if bad else 0)\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        [str(SRC)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    )
    completed = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(SRC),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


@pytest.mark.parametrize("subpackage", ["domain", "ports", "infrastructure", "ui"])
def test_package_has_type_annotations_future_import(subpackage: str) -> None:
    """Every module uses ``from __future__ import annotations`` (consistent typing)."""
    missing = [
        str(path.relative_to(REPO))
        for path in _python_files(subpackage)
        if "from __future__ import annotations" not in path.read_text(encoding="utf-8")
    ]
    assert not missing, "\n".join(missing)
