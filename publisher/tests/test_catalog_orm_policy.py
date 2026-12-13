"""ORM policy gate: no ``sqlite3``, no hand-built data SQL, no raw DDL strings.

The user requirement is that *all* database access goes through SQLAlchemy 2.0
ORM.  Only PRAGMAs, ``BEGIN IMMEDIATE``, ``user_version`` and DDL may use the
dialect-level escape hatches; DDL itself must come from declarative metadata
(``CreateTable`` compilation), never from a literal ``CREATE TABLE`` string.

The scan is AST-based (not a text grep), so comments/docstrings cannot hide or
fake compliance, and f-strings are inspected for their literal segments.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

CATALOG_DIR = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "bucket_publisher"
    / "infrastructure"
    / "catalog"
)

DATA_VERBS = re.compile(r"\b(?:select|insert|update|delete)\b", re.IGNORECASE)
RAW_DDL = re.compile(r"\bcreate\s+(?:unique\s+)?(?:table|index)\b", re.IGNORECASE)
ALLOWED_DRIVER_PREFIX = re.compile(r"^(?:PRAGMA\s|BEGIN\s)")


def catalog_sources() -> list[Path]:
    files = sorted(
        path for path in CATALOG_DIR.rglob("*.py") if "__pycache__" not in path.parts
    )
    assert files, f"no catalog sources under {CATALOG_DIR}"
    return files


def _function_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _string_literal(node: ast.expr) -> str | None:
    """Literal string for Constants / f-strings (non-constant parts become ``{}``)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        chunks: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                chunks.append(value.value)
            else:
                chunks.append("{}")
        return "".join(chunks)
    return None


def _docstring_constants(tree: ast.AST) -> set[int]:
    """Ids of Constant nodes used as module/class/function docstrings."""
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            docstrings.add(id(first.value))
    return docstrings


def scan_source(path: Path) -> list[str]:
    """Return policy violations found in one module."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    docstrings = _docstring_constants(tree)
    violations: list[str] = []
    for node in ast.walk(tree):
        # 1) No sqlite3 import (nor alias); SQLAlchemy is the only DB surface.
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "sqlite3" or alias.name.startswith("sqlite3."):
                    violations.append(f"{path.name}:{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "sqlite3" or module.startswith("sqlite3."):
                violations.append(f"{path.name}:{node.lineno}: from {module} import ...")

        # 2) No raw CREATE TABLE/INDEX string literal (outside docstrings).
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and RAW_DDL.search(node.value)
        ):
            violations.append(
                f"{path.name}:{node.lineno}: raw DDL literal {node.value!r}"
            )

        # 3) Data verbs inside execute()/exec_driver_sql()/text() arguments.
        if isinstance(node, ast.Call):
            function = _function_name(node.func)
            if function in {"execute", "exec_driver_sql", "text"}:
                for argument in node.args:
                    literal = _string_literal(argument)
                    if literal is not None and DATA_VERBS.search(literal):
                        violations.append(
                            f"{path.name}:{node.lineno}: "
                            f"data SQL passed to {function}(): {literal!r}"
                        )
            # 4) exec_driver_sql is limited to PRAGMA / BEGIN statements.
            if function == "exec_driver_sql":
                first = _string_literal(node.args[0]) if node.args else None
                if first is None or not ALLOWED_DRIVER_PREFIX.match(first):
                    violations.append(
                        f"{path.name}:{node.lineno}: "
                        f"exec_driver_sql outside PRAGMA/BEGIN: {first!r}"
                    )

        # 5) A literal that *starts* with a data verb is a hidden SQL string.
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and re.match(r"^\s*(?:select|insert|update|delete)\b", node.value, re.I)
        ):
            violations.append(
                f"{path.name}:{node.lineno}: SQL-looking literal {node.value!r}"
            )
    return violations


# --------------------------------------------------------------------------- #
# policies
# --------------------------------------------------------------------------- #
def test_package_has_no_sqlite3_import() -> None:
    offenders: list[str] = []
    for path in catalog_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                offenders.extend(
                    f"{path.name}: import {alias.name}"
                    for alias in node.names
                    if alias.name == "sqlite3" or alias.name.startswith("sqlite3.")
                )
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                if module == "sqlite3" or module.startswith("sqlite3."):
                    offenders.append(f"{path.name}: from {module} import ...")
    assert not offenders, "\n".join(offenders)


def test_package_has_zero_raw_data_sql() -> None:
    violations: list[str] = []
    for path in catalog_sources():
        violations.extend(scan_source(path))
    assert not violations, "\n".join(violations)


def test_package_has_no_raw_create_ddl_strings() -> None:
    offenders: list[str] = []
    for path in catalog_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = _docstring_constants(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docstrings
                and RAW_DDL.search(node.value)
            ):
                offenders.append(f"{path.name}:{node.lineno}: {node.value!r}")
    assert not offenders, "\n".join(offenders)


def test_only_sqlalchemy_imports_database_machinery() -> None:
    """Every catalog module that touches the DB must use SQLAlchemy."""
    sources = {path.name: path.read_text(encoding="utf-8") for path in catalog_sources()}
    for name in ("engine.py", "migrations.py", "orm.py", "repositories.py", "sqlite_catalog.py"):
        assert "sqlalchemy" in sources[name], f"{name} does not import sqlalchemy"
    assert "sqlite3" not in "".join(sources.values())


def test_orm_metadata_and_version_columns_are_declarative() -> None:
    orm_source = (CATALOG_DIR / "orm.py").read_text(encoding="utf-8")
    assert "DeclarativeBase" in orm_source
    assert "mapped_column" in orm_source
    assert "Mapped[" in orm_source
    # Six mutable tables map their revision with version_id_col...
    assert orm_source.count('"version_id_col": revision') == 6
    # ...and eight tables are declared.
    assert orm_source.count("__tablename__") == 8


def test_repositories_use_orm_expressions_only() -> None:
    source = (CATALOG_DIR / "repositories.py").read_text(encoding="utf-8")
    assert "from sqlalchemy import delete, func, or_, select" in source
    assert "session.get(" in source
    assert "exec_driver_sql" not in source
    assert "select(" in source
    assert "delete(" in source


def test_engine_module_limits_driver_sql_to_pragmas_and_begin() -> None:
    tree = ast.parse((CATALOG_DIR / "engine.py").read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and _function_name(node.func) == "exec_driver_sql"
    ]
    assert calls, "engine.py must contain the allowed PRAGMA/BEGIN escapes"
    for call in calls:
        first = _string_literal(call.args[0]) if call.args else None
        assert first is not None, call.lineno
        assert ALLOWED_DRIVER_PREFIX.match(first), first


def test_policy_scan_detects_a_planted_violation(tmp_path: Path) -> None:
    """The scanner is not vacuously green: it flags real hand-built SQL."""
    planted = tmp_path / "planted.py"
    planted.write_text(
        "import sqlite3\n"
        "def bad(session):\n"
        '    session.execute("SELECT * FROM entries")\n'
        ,
        encoding="utf-8",
    )
    violations = scan_source(planted)
    assert any("sqlite3" in violation for violation in violations)
    assert any("data SQL" in violation for violation in violations)


if __name__ == "__main__":  # pragma: no cover - manual diagnostics
    failures = []
    for path in catalog_sources():
        failures.extend(scan_source(path))
    pytest.fail("\n".join(failures)) if failures else print("policy scan clean")
