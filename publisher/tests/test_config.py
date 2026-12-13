"""TOML configuration adapters: defaults, atomic replace, unknown-key survival.

The two files are app-level state, not database rows (ADR-019): a missing key
falls back to the dataclass default, a broken file is never overwritten, and a
failed ``os.replace`` keeps the old bytes.
"""

from __future__ import annotations

import logging
import os
import tomllib
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bucket_publisher.domain.errors import StorageError
from bucket_publisher.infrastructure.config import (
    FileLock,
    TomlConfigStore,
    TomlUiSettings,
    atomic_write_bytes,
)
from bucket_publisher.ports.settings import (
    AppConfig,
    ExportSettings,
    ProbeSettings,
    UiPreferences,
    UploadSettings,
)

NOW = datetime(2026, 4, 5, 6, 7, 8, 9000, tzinfo=timezone.utc)
MIB = 1024 * 1024


def raw_toml(path: Path) -> dict:
    with open(path, "rb") as handle:
        return tomllib.load(handle)


@pytest.fixture()
def config_store(tmp_path: Path) -> TomlConfigStore:
    return TomlConfigStore(tmp_path / "config.toml")


@pytest.fixture()
def ui_store(tmp_path: Path) -> TomlUiSettings:
    return TomlUiSettings(tmp_path / "ui.toml")


# --------------------------------------------------------------------------- #
# config.toml
# --------------------------------------------------------------------------- #
def test_missing_file_returns_defaults_without_creating_it(
    config_store: TomlConfigStore, tmp_path: Path
) -> None:
    assert config_store.load() == AppConfig()
    assert not (tmp_path / "config.toml").exists()
    assert config_store.path().endswith("config.toml")


def test_missing_keys_fall_back_to_dataclass_defaults(config_store: TomlConfigStore) -> None:
    Path(config_store.path()).write_text(
        "config_version = 1\n"
        "[workspace]\n"
        "active_profile_id = 4\n"
        "[upload]\n"
        "single_put_threshold = 1024\n",
        encoding="utf-8",
    )
    config = config_store.load()
    assert config.active_profile_id == 4
    assert config.config_version == 1
    assert config.upload.single_put_threshold == 1024
    assert config.upload.part_size == UploadSettings().part_size
    assert config.upload.max_concurrent_jobs == UploadSettings().max_concurrent_jobs
    assert config.probe == ProbeSettings()
    assert config.export == ExportSettings()


def test_wrong_types_fall_back_per_key(config_store: TomlConfigStore) -> None:
    Path(config_store.path()).write_text(
        "[upload]\n"
        'part_size = "big"\n'
        "max_parts = true\n"
        'retry_base = "fast"\n'
        "session_ttl = 120\n"
        "[workspace]\n"
        'active_profile_id = "nope"\n',
        encoding="utf-8",
    )
    config = config_store.load()
    assert config.upload.part_size == UploadSettings().part_size
    assert config.upload.max_parts == UploadSettings().max_parts
    assert config.upload.retry_base == UploadSettings().retry_base
    assert config.upload.session_ttl == 120
    assert config.active_profile_id is None


def test_broken_file_returns_defaults_and_is_not_overwritten(
    config_store: TomlConfigStore, caplog: pytest.LogCaptureFixture
) -> None:
    path = Path(config_store.path())
    path.write_bytes(b"this is not toml [\n")
    before = path.read_bytes()

    with caplog.at_level(
        logging.WARNING,
        logger="bucket_publisher.infrastructure.config.toml_config",
    ):
        assert config_store.load() == AppConfig()
    assert path.read_bytes() == before
    assert any("config.invalid" in record.message for record in caplog.records)

    with pytest.raises(StorageError):
        config_store.save(AppConfig(active_profile_id=1))
    assert path.read_bytes() == before


def test_atomic_replace_failure_keeps_old_bytes(
    config_store: TomlConfigStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_store.save(AppConfig(active_profile_id=1))
    path = Path(config_store.path())
    old = path.read_bytes()

    def exploding_replace(*args, **kwargs):
        raise PermissionError(13, "target is held by another program")

    monkeypatch.setattr(os, "replace", exploding_replace)
    with pytest.raises(StorageError):
        config_store.save(AppConfig(active_profile_id=2))
    assert path.read_bytes() == old
    assert list(tmp_path.glob(".bsp-tmp-*")) == []


def test_unknown_keys_are_preserved_on_write(config_store: TomlConfigStore) -> None:
    path = Path(config_store.path())
    path.write_text(
        'custom_key = "keep"\n'
        "[workspace]\n"
        "active_profile_id = 1\n"
        "[upload]\n"
        "future_knob = 9\n"
        "[custom_section]\n"
        "x = 1\n"
        "[[custom_list]]\n"
        'name = "a"\n'
        "[[custom_list]]\n"
        'name = "b"\n',
        encoding="utf-8",
    )
    config_store.save(
        AppConfig(
            active_profile_id=3,
            upload=replace(UploadSettings(), part_size=32 * MIB),
        )
    )
    document = raw_toml(path)
    assert document["custom_key"] == "keep"
    assert document["custom_section"]["x"] == 1
    assert document["custom_list"] == [{"name": "a"}, {"name": "b"}]
    assert document["upload"]["future_knob"] == 9
    assert document["workspace"]["active_profile_id"] == 3
    assert document["upload"]["part_size"] == 32 * MIB
    assert document["config_version"] == 1


def test_set_active_profile_writes_only_config(config_store: TomlConfigStore, tmp_path: Path) -> None:
    config_store.set_active_profile(9)
    assert config_store.load().active_profile_id == 9
    assert raw_toml(Path(config_store.path()))["workspace"]["active_profile_id"] == 9
    assert not (tmp_path / "ui.toml").exists()

    config_store.set_active_profile(None)
    assert config_store.load().active_profile_id is None
    assert "active_profile_id" not in raw_toml(Path(config_store.path())).get(
        "workspace", {}
    )


def test_set_export_result_round_trip(config_store: TomlConfigStore) -> None:
    config_store.set_export_result(
        path="C:/out/sync_map.toml", sha256="f" * 64, at=NOW
    )
    config = config_store.load()
    assert config.export.last_path == "C:/out/sync_map.toml"
    assert config.export.last_sha256 == "f" * 64
    assert config.export.last_at == NOW


def test_fsync_runs_before_os_replace(
    config_store: TomlConfigStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    real_fsync = os.fsync
    real_replace = os.replace

    def recording_fsync(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    def recording_replace(source, target) -> None:
        events.append("replace")
        real_replace(source, target)

    monkeypatch.setattr(os, "fsync", recording_fsync)
    monkeypatch.setattr(os, "replace", recording_replace)
    config_store.save(AppConfig(active_profile_id=5))
    assert events == ["fsync", "replace"]


# --------------------------------------------------------------------------- #
# ui.toml
# --------------------------------------------------------------------------- #
def test_ui_missing_file_returns_defaults(ui_store: TomlUiSettings, tmp_path: Path) -> None:
    assert ui_store.load() == UiPreferences()
    assert not (tmp_path / "ui.toml").exists()


def test_ui_round_trip_and_unknown_keys(ui_store: TomlUiSettings) -> None:
    path = Path(ui_store.path())
    path.write_text(
        "[window]\n"
        'geometry = "initial"\n'
        "[custom]\n"
        "keep = true\n",
        encoding="utf-8",
    )
    assert ui_store.load().window_geometry == "initial"

    preferences = UiPreferences(
        language="en-US",
        theme="dark",
        motion="auto",
        window_geometry="geometry-blob",
        window_state="state-blob",
        rail_collapsed=True,
        onboarding_done=True,
        column_widths={"key": 220, "dest": 260},
    )
    ui_store.save(preferences)
    assert ui_store.load() == preferences
    document = raw_toml(path)
    assert document["custom"]["keep"] is True
    assert document["entries"]["column_widths"] == {"key": 220, "dest": 260}


def test_ui_atomic_failure_keeps_old_bytes(
    ui_store: TomlUiSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ui_store.save(UiPreferences(theme="dark"))
    path = Path(ui_store.path())
    old = path.read_bytes()

    def exploding_replace(*args, **kwargs):
        raise PermissionError(13, "target is held by another program")

    monkeypatch.setattr(os, "replace", exploding_replace)
    with pytest.raises(StorageError):
        ui_store.save(UiPreferences(theme="default"))
    assert path.read_bytes() == old


def test_ui_broken_file_is_not_overwritten(ui_store: TomlUiSettings) -> None:
    path = Path(ui_store.path())
    path.write_bytes(b"broken = [\n")
    before = path.read_bytes()
    assert ui_store.load() == UiPreferences()
    with pytest.raises(StorageError):
        ui_store.save(UiPreferences(theme="dark"))
    assert path.read_bytes() == before


def test_config_and_ui_documents_do_not_share_sections(
    config_store: TomlConfigStore, ui_store: TomlUiSettings
) -> None:
    config_store.save(AppConfig(active_profile_id=1))
    ui_store.save(UiPreferences())
    config_keys = set(raw_toml(Path(config_store.path()))) - {"config_version"}
    ui_keys = set(raw_toml(Path(ui_store.path())))
    assert config_keys.isdisjoint(ui_keys)
    assert config_keys == {"workspace", "upload", "probe", "export"}
    assert ui_keys == {"window", "appearance", "i18n", "entries", "shell", "onboarding"}


# --------------------------------------------------------------------------- #
# shared primitives
# --------------------------------------------------------------------------- #
def test_atomic_write_bytes_replaces_and_leaves_no_temp(tmp_path: Path) -> None:
    target = tmp_path / "payload.bin"
    atomic_write_bytes(target, b"first")
    atomic_write_bytes(target, b"second")
    assert target.read_bytes() == b"second"
    assert list(tmp_path.glob(".bsp-tmp-*")) == []


def test_file_lock_admits_one_writer(tmp_path: Path) -> None:
    path = tmp_path / "state" / ".lock"
    first = FileLock(path)
    second = FileLock(path)
    try:
        assert first.acquire() is True
        assert first.locked is True
        assert second.acquire() is False
    finally:
        first.release()
        second.release()
    assert first.acquire() is True
    first.release()
    assert second.acquire() is True
    second.release()


def test_upload_network_timeouts_are_bounded() -> None:
    settings = UploadSettings()
    assert settings.connect_timeout <= 10.0
    assert settings.read_timeout_floor <= 120.0
    # A 48 MiB part on a 1 MB/s link still has a finite, < 10 min ceiling.
    assert settings.read_timeout_for(48 * MIB) < 600.0
