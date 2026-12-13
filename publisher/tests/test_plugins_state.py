"""Contract tests for ``data_dir/plugins/state.toml`` (PLUGIN-CONTRACT section 4).

The state file is the host's *only* plugin state location (ADR-020): it must be
atomic, conservative on corruption, and completely independent from the
workspace database. These tests drive the file directly and through the loader,
and assert the loader never creates or touches a catalog.
"""

from __future__ import annotations

import ast
import os
import sys
from pathlib import Path

import pytest

from bucket_publisher import plugin_api
from bucket_publisher.plugins import state_store as state_store_module
from bucket_publisher.plugins.diagnostics import Codes, DiagnosticSink
from bucket_publisher.plugins.loader import PluginLoader
from bucket_publisher.plugins.state_store import (
    STATE_FILE_NAME,
    STATE_REASONS,
    PluginState,
    StateStore,
)

REPO = Path(__file__).resolve().parents[1]
FIXTURES = REPO / "tests" / "fixtures" / "plugins"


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


def make_store(tmp_path: Path, *, clock=None) -> StateStore:
    return StateStore(tmp_path / "data" / "plugins" / STATE_FILE_NAME, clock=clock)


def make_loader(tmp_path: Path, plugin_root: Path) -> PluginLoader:
    return PluginLoader(
        data_dir=tmp_path / "data",
        plugin_root=plugin_root,
        use_env_roots=False,
        state_store=StateStore.for_data_dir(tmp_path / "data"),
    )


# ---------------------------------------------------------------------------
# Location and schema
# ---------------------------------------------------------------------------


def test_store_path_is_data_dir_plugins_state_toml(tmp_path: Path) -> None:
    store = StateStore.for_data_dir(tmp_path / "data")
    assert store.path == tmp_path / "data" / "plugins" / STATE_FILE_NAME
    assert store.path.name == "state.toml"


def test_roundtrip_keeps_every_field(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.set_enabled(
        "com.example.ok",
        False,
        reason="crash",
        failure_count=5,
        last_error="plugin.error.handler_raised",
    )

    snapshot = store.load()
    state = snapshot.get("com.example.ok")

    assert snapshot.corrupt is False
    assert state is not None
    assert state.enabled is False
    assert state.reason == "crash"
    assert state.failure_count == 5
    assert state.last_error == "plugin.error.handler_raised"
    assert state.updated_at > 0
    assert state.updated_at == pytest.approx(state.updated_at)  # plain int ms
    assert isinstance(state.updated_at, int)


def test_written_file_has_the_documented_shape(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.set_enabled("com.example.b", True)
    store.set_enabled("com.example.a", False, reason="user_disabled")

    payload = store.path.read_text(encoding="utf-8")

    assert payload.endswith("\n")
    assert "\r" not in payload  # LF only
    assert payload.count("[[plugin]]") == 2
    assert "state.toml" in payload.splitlines()[0]
    # sorted by id, so the file is reproducible
    assert payload.index('id = "com.example.a"') < payload.index('id = "com.example.b"')
    for key in ("id", "enabled", "reason", "failure_count", "last_error", "updated_at"):
        assert f"{key} = " in payload


def test_reason_vocabulary_is_the_contract_enum() -> None:
    assert STATE_REASONS == {"crash", "integrity", "manifest", "import", "user_disabled", "ok"}
    assert plugin_api.STATE_REASONS == STATE_REASONS


def test_missing_file_means_everything_enabled(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    snapshot = store.load()

    assert snapshot.corrupt is False
    assert snapshot.states == {}
    assert snapshot.is_enabled("com.example.ok")
    assert snapshot.disabled_ids == frozenset()


# ---------------------------------------------------------------------------
# Atomic replace
# ---------------------------------------------------------------------------


def test_write_is_atomic_and_failure_keeps_old_bytes(tmp_path: Path, monkeypatch) -> None:
    store = make_store(tmp_path)
    store.set_enabled("com.example.ok", False)
    before = store.path.read_bytes()

    def boom(src, dst):  # noqa: ANN001 - patched os.replace signature
        raise OSError("disk is on fire")

    monkeypatch.setattr(state_store_module.os, "replace", boom)
    with pytest.raises(OSError):
        store.set_enabled("com.example.ok", True)

    assert store.path.read_bytes() == before
    leftovers = [p.name for p in store.path.parent.iterdir() if p.name != STATE_FILE_NAME]
    assert leftovers == []  # temp file cleaned up


def test_disable_then_manual_enable_clears_failure_count(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.set_enabled("com.example.ok", False, reason="crash", failure_count=5)

    store.enable("com.example.ok")

    state = store.load().get("com.example.ok")
    assert state is not None
    assert state.enabled is True
    assert state.reason == "ok"
    assert state.failure_count == 0


def test_record_failure_keeps_enablement(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.record_failure("com.example.ok", failure_count=3, last_error=Codes.HANDLER_RAISED)

    state = store.load().get("com.example.ok")
    assert state is not None
    assert state.enabled is True
    assert state.failure_count == 3
    assert state.last_error == Codes.HANDLER_RAISED


def test_last_error_is_redacted_before_it_hits_disk(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    plugin_api.register_secret("super-secret-material")
    try:
        store.set_enabled(
            "com.example.ok",
            False,
            reason="crash",
            last_error="Authorization: Bearer super-secret-material",
        )
    finally:
        plugin_api.clear_known_secrets()

    payload = store.path.read_text(encoding="utf-8")
    assert "super-secret-material" not in payload
    assert "***" in payload


# ---------------------------------------------------------------------------
# Corruption is conservative
# ---------------------------------------------------------------------------


def test_corrupt_file_disables_everything(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.path.parent.mkdir(parents=True)
    store.path.write_text("[[plugin]\nid = 1\n", encoding="utf-8")
    sink = DiagnosticSink()
    store = StateStore(store.path, sink=sink)

    snapshot = store.load()

    assert snapshot.corrupt is True
    assert snapshot.locked_down is True
    assert snapshot.is_enabled("com.example.ok") is False
    assert sink.has(Codes.STATE_CORRUPT)


def test_wrong_root_type_is_corrupt(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.path.parent.mkdir(parents=True)
    store.path.write_text('plugin = "nope"\n', encoding="utf-8")

    snapshot = store.load()

    assert snapshot.corrupt is True
    assert snapshot.is_enabled("com.example.ok") is False


def test_corrupt_state_skips_every_plugin_without_importing(tmp_path) -> None:
    plugin_root = tmp_path / "plugins"
    plugin_root.mkdir()
    import shutil

    shutil.copytree(FIXTURES / "ok_plugin", plugin_root / "ok_plugin")
    data_plugins = tmp_path / "data" / "plugins"
    data_plugins.mkdir(parents=True)
    (data_plugins / STATE_FILE_NAME).write_text("not toml at all ][", encoding="utf-8")

    loader = make_loader(tmp_path, plugin_root)
    result = loader.load()

    record = result.get("com.example.ok")
    assert record is not None
    assert record.state == "quarantined"
    assert record.reason == "user_disabled"
    assert Codes.STATE_CORRUPT in result.codes()
    assert imported_ids() == []


def test_invalid_entries_are_skipped_and_flagged(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.path.parent.mkdir(parents=True)
    store.path.write_text(
        "\n".join(
            [
                "[[plugin]]",
                'id = "com.example.bad-enabled"',
                'enabled = "yes"',
                'reason = "ok"',
                "",
                "[[plugin]]",
                'id = "com.example.weird-reason"',
                "enabled = false",
                'reason = "meteor"',
                "",
                "[[plugin]]",
                'id = "com.example.bad-enabled"',
                "enabled = false",
                'reason = "user_disabled"',
                "",
                "[[plugin]]",
                "enabled = false",
                "",
            ]
        ),
        encoding="utf-8",
    )
    sink = DiagnosticSink()
    store = StateStore(store.path, sink=sink)

    snapshot = store.load()

    assert snapshot.corrupt is False
    assert snapshot.get("com.example.bad-enabled").enabled is True  # first row wins
    assert snapshot.get("com.example.weird-reason").reason == "meteor"
    assert sink.has(Codes.STATE_INVALID_ENTRY)
    assert len(snapshot.states) == 2


# ---------------------------------------------------------------------------
# Isolation from the workspace database
# ---------------------------------------------------------------------------


def test_disabled_plugin_stays_disabled_after_the_database_is_deleted(tmp_path) -> None:
    plugin_root = tmp_path / "plugins"
    plugin_root.mkdir()
    import shutil

    shutil.copytree(FIXTURES / "ok_plugin", plugin_root / "ok_plugin")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    workspace = data_dir / "workspace.sqlite"
    workspace.write_bytes(b"SQLite format 3\x00not-a-real-db")

    store = StateStore.for_data_dir(data_dir)
    store.set_enabled("com.example.ok", False, reason="user_disabled")

    workspace.unlink()  # deleting the workspace DB must not change plugin state

    loader = make_loader(tmp_path, plugin_root)
    result = loader.load()

    record = result.get("com.example.ok")
    assert record is not None
    assert record.state == "quarantined"
    assert record.reason == "user_disabled"
    assert imported_ids() == []
    assert not workspace.exists()
    assert not (tmp_path / "data" / "workspace.sqlite").exists()  # loader never creates it


def test_plugin_host_modules_never_import_sqlite3() -> None:
    """AST gate for the host side of ADR-020 (plugins may not, host may not)."""
    sources = [
        REPO / "src" / "bucket_publisher" / "plugin_api.py",
        REPO / "src" / "bucket_publisher" / "ports" / "plugin_extensions.py",
        *sorted((REPO / "src" / "bucket_publisher" / "plugins").rglob("*.py")),
    ]
    offenders: list[str] = []
    for path in sources:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                if name == "sqlite3" or name.startswith("sqlite3."):
                    offenders.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert not offenders, offenders


def test_state_store_does_not_reference_a_workspace_path() -> None:
    source = (REPO / "src" / "bucket_publisher" / "plugins" / "state_store.py").read_text(
        encoding="utf-8"
    )
    assert "workspace.sqlite" not in source
    assert "sqlite3.connect" not in source


def test_no_plugin_table_is_ever_written(tmp_path: Path) -> None:
    """The only file plugin state writes is ``state.toml`` (nothing else exists)."""
    store = make_store(tmp_path)
    store.set_enabled("com.example.ok", False)

    created = sorted(
        path.relative_to(tmp_path).as_posix()
        for path in (tmp_path / "data").rglob("*")
        if path.is_file()
    )

    assert created == ["data/plugins/state.toml"]
