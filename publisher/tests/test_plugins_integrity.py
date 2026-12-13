"""Contract tests for ``plugin.sha256`` (PLUGIN-CONTRACT section 3, R2-01).

The sidecar is byte-exact on purpose: 64 lowercase hex, **two** spaces, POSIX
relative path, C-locale sort, LF endings, ``*.py`` only, ``__pycache__``
excluded. Everything else here checks the four fatal states, and that none of
them imports a single line of plugin code.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from bucket_publisher.plugins.diagnostics import Codes
from bucket_publisher.plugins.hash_plugin import (
    HASH_LINE_PATTERN,
    MANIFEST_NAME,
    compute_digests,
    main,
    parse_manifest_text,
    python_files,
    render_manifest,
    verify_plugin,
    write_manifest,
)
from bucket_publisher.plugins.loader import PluginLoader
from bucket_publisher.plugins.state_store import StateStore

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures" / "plugins"
OK_PLUGIN = FIXTURES / "ok_plugin"


def imported_ids() -> list[str]:
    return list(getattr(sys, "__bsp_test_imports__", []))


def reset_imports() -> None:
    if hasattr(sys, "__bsp_test_imports__"):
        delattr(sys, "__bsp_test_imports__")


@pytest.fixture(autouse=True)
def _isolated_plugin_modules():
    reset_imports()
    before = {name for name in sys.modules if name.startswith("bsp_plugin_")}
    yield
    reset_imports()
    for name in [n for n in sys.modules if n.startswith("bsp_plugin_") and n not in before]:
        sys.modules.pop(name, None)


def install_fixture(tmp_path: Path, name: str = "ok_plugin") -> Path:
    target = tmp_path / "plugins" / name
    shutil.copytree(FIXTURES / name, target)
    return target


def make_loader(tmp_path: Path, plugin_root: Path) -> PluginLoader:
    return PluginLoader(
        data_dir=tmp_path / "data",
        plugin_root=plugin_root,
        use_env_roots=False,
        state_store=StateStore.for_data_dir(tmp_path / "data"),
    )


# ---------------------------------------------------------------------------
# Generation: exact bytes
# ---------------------------------------------------------------------------


def test_sidecar_format_is_sha256sum_compatible() -> None:
    text = render_manifest(OK_PLUGIN)

    assert text.endswith("\n")
    assert "\r" not in text
    lines = text.splitlines()
    assert lines
    for line in lines:
        match = HASH_LINE_PATTERN.match(line)
        assert match, f"bad line: {line!r}"
        digest, relative = match.groups()
        assert len(digest) == 64
        assert digest == digest.lower()
        assert line[64:66] == "  "  # exactly two spaces
        assert "\\" not in relative
        assert relative.endswith(".py")
        assert "__pycache__" not in relative


def test_sidecar_on_disk_matches_render() -> None:
    payload = (OK_PLUGIN / MANIFEST_NAME).read_text(encoding="utf-8")
    assert payload == render_manifest(OK_PLUGIN)


def test_only_python_files_are_covered(tmp_path: Path) -> None:
    plugin = install_fixture(tmp_path)
    (plugin / "__pycache__").mkdir()
    (plugin / "__pycache__" / "junk.py").write_text("x = 1\n", encoding="utf-8")
    (plugin / "notes.txt").write_text("not covered\n", encoding="utf-8")
    (plugin / "data.pyc").write_bytes(b"\x00")

    files = python_files(plugin)

    assert files == ["__init__.py", "plugin.py"]
    assert "__pycache__/junk.py" not in files
    assert "notes.txt" not in files


def test_c_locale_sort_orders_by_bytes(tmp_path: Path) -> None:
    plugin = tmp_path / "com.example.sorting"
    plugin.mkdir()
    # LC_ALL=C sorts uppercase before lowercase; Python's default str sort does not.
    for name in ("Zebra.py", "alpha.py"):
        (plugin / name).write_text("x = 1\n", encoding="utf-8")

    assert python_files(plugin) == ["Zebra.py", "alpha.py"]
    write_manifest(plugin)
    lines = (plugin / MANIFEST_NAME).read_text(encoding="utf-8").splitlines()
    assert [line.split("  ", 1)[1] for line in lines] == ["Zebra.py", "alpha.py"]


def test_write_manifest_then_check_passes(tmp_path: Path) -> None:
    plugin = install_fixture(tmp_path)
    (plugin / MANIFEST_NAME).unlink()

    assert main([str(plugin), "--quiet"]) == 0
    assert verify_plugin(plugin).ok
    assert len(compute_digests(plugin)) == 2


def test_cli_check_detects_tampering(tmp_path: Path, capsys) -> None:
    plugin = install_fixture(tmp_path)
    assert main([str(plugin), "--check", "--quiet"]) == 0

    plugin.joinpath("plugin.py").write_text("# changed\n", encoding="utf-8")

    assert main([str(plugin), "--check"]) == 1
    assert Codes.INTEGRITY in capsys.readouterr().err


def test_cli_rejects_missing_directory(tmp_path: Path) -> None:
    assert main([str(tmp_path / "nope")]) == 2
    assert main([str(tmp_path / "nope"), "--check"]) == 2


def test_module_runner_is_the_documented_command(tmp_path: Path) -> None:
    """``python -m bucket_publisher.plugins.hash_plugin <dir> [--check]``."""
    import os
    import subprocess

    plugin = install_fixture(tmp_path)
    (plugin / MANIFEST_NAME).unlink()
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    base = [sys.executable, "-m", "bucket_publisher.plugins.hash_plugin", str(plugin)]

    generated = subprocess.run(
        base + ["--quiet"], capture_output=True, text=True, env=env, timeout=120
    )
    assert generated.returncode == 0, generated.stderr
    assert (plugin / MANIFEST_NAME).is_file()

    checked = subprocess.run(
        base + ["--check", "--quiet"], capture_output=True, text=True, env=env, timeout=120
    )
    assert checked.returncode == 0, checked.stderr

    plugin.joinpath("plugin.py").write_text("# tampered\n", encoding="utf-8")
    failed = subprocess.run(
        base + ["--check"], capture_output=True, text=True, env=env, timeout=120
    )
    assert failed.returncode == 1
    assert Codes.INTEGRITY in failed.stderr


def test_parse_rejects_single_space_separator() -> None:
    entries, error = parse_manifest_text("a" * 64 + " plugin.py\n")

    assert entries == {}
    assert error.startswith("manifest_format:")


@pytest.mark.parametrize(
    "line",
    [
        "a" * 63 + "  short.py",  # digest too short
        "A" * 64 + "  upper.py",  # uppercase hex
        "a" * 64 + "  ../escape.py",  # traversal
        "a" * 64 + "  /abs.py",  # absolute
        "a" * 64 + "  dir\\win.py",  # backslash
        "a" * 64 + "  notes.txt",  # not a .py
        "a" * 64 + "  __pycache__/x.py",  # cache dir
    ],
)
def test_parse_rejects_bad_entries(line: str) -> None:
    entries, error = parse_manifest_text(line + "\n")
    assert entries == {}
    assert error


def test_parse_rejects_duplicate_paths() -> None:
    line = "a" * 64 + "  plugin.py\n"
    entries, error = parse_manifest_text(line + line)
    assert entries == {}
    assert error.endswith("duplicate")


# ---------------------------------------------------------------------------
# The four fatal states + "no import happened"
# ---------------------------------------------------------------------------


def _case_missing_sidecar(plugin: Path) -> None:
    (plugin / MANIFEST_NAME).unlink()


def _case_registered_but_absent(plugin: Path) -> None:
    (plugin / "plugin.py").unlink()


def _case_extra_unregistered(plugin: Path) -> None:
    (plugin / "extra_module.py").write_text("VALUE = 1\n", encoding="utf-8")


def _case_digest_mismatch(plugin: Path) -> None:
    with (plugin / "plugin.py").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write("\n# tampered after packaging\n")


INTEGRITY_CASES = [
    ("missing_sidecar", _case_missing_sidecar, "manifest_missing"),
    ("registered_but_absent", _case_registered_but_absent, "file_missing:plugin.py"),
    ("extra_unregistered", _case_extra_unregistered, "file_unregistered:extra_module.py"),
    ("digest_mismatch", _case_digest_mismatch, "digest_mismatch:plugin.py"),
]


@pytest.mark.parametrize(
    ("case", "mutate", "expected_detail"), INTEGRITY_CASES, ids=[c[0] for c in INTEGRITY_CASES]
)
def test_four_integrity_states_are_fatal_and_import_nothing(
    tmp_path: Path, case: str, mutate, expected_detail: str
) -> None:
    plugin = install_fixture(tmp_path)
    mutate(plugin)

    report = verify_plugin(plugin)
    assert not report.ok
    assert report.code == Codes.INTEGRITY
    assert report.detail == expected_detail

    loader = make_loader(tmp_path, plugin.parent)
    result = loader.load()

    record = result.get("com.example.ok")
    assert record is not None
    assert record.state == "quarantined"
    assert record.reason == "integrity"
    assert Codes.INTEGRITY in result.codes()
    assert imported_ids() == []  # 0 imports: validation precedes import
    assert "bsp_plugin_com.example.ok" not in sys.modules


def test_verified_fixture_is_accepted(tmp_path: Path) -> None:
    plugin = install_fixture(tmp_path)
    report = verify_plugin(plugin)

    assert report.ok
    assert report.file_count == 2
    loader = make_loader(tmp_path, plugin.parent)
    result = loader.load()
    record = result.get("com.example.ok")
    assert record is not None
    assert record.state == "loaded"
    assert imported_ids() == ["com.example.ok"]


def test_every_repository_fixture_sidecar_verifies() -> None:
    checked = 0
    for plugin_dir in sorted(FIXTURES.iterdir()):
        if not plugin_dir.is_dir() or not (plugin_dir / "plugin.toml").is_file():
            continue
        report = verify_plugin(plugin_dir)
        assert report.ok, (plugin_dir.name, report.code, report.detail)
        checked += 1
    assert checked >= 8


def test_missing_plugin_directory_reports_integrity() -> None:
    report = verify_plugin(Path("definitely-not-a-plugin-dir"))
    assert not report.ok
    assert report.detail == "plugin_dir_missing"
