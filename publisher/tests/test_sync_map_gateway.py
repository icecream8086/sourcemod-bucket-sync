"""Sync-map gateway: bytes in, atomic replace out (DOMAIN-MODEL section 5.3).

The gateway owns no TOML semantics; it only reads bytes and performs the
Windows-aware atomic replace, with the old file's bytes surviving any failure.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from bucket_publisher.domain.errors import StorageError
from bucket_publisher.infrastructure.config import atomic as atomic_module
from bucket_publisher.infrastructure.sync_map import (
    DEFAULT_RETRY_DELAYS,
    EXPORT_ATOMIC_REPLACE_FAILED,
    STORE_READ,
    TomlGateway,
)


@pytest.fixture()
def gateway() -> TomlGateway:
    return TomlGateway()


def test_write_read_exists_round_trip(gateway: TomlGateway, tmp_path: Path) -> None:
    path = tmp_path / "sync_map.toml"
    assert gateway.exists(str(path)) is False
    payload = b'[[files]]\nkey = "maps/a.vpk"\n'
    gateway.write_atomic(str(path), payload)
    assert gateway.exists(str(path)) is True
    assert gateway.read_bytes(str(path)) == payload
    assert list(tmp_path.glob(".bsp-tmp-*")) == []


def test_read_missing_file_raises_store_read(gateway: TomlGateway, tmp_path: Path) -> None:
    with pytest.raises(StorageError) as caught:
        gateway.read_bytes(str(tmp_path / "absent.toml"))
    assert caught.value.code == STORE_READ
    assert caught.value.path.endswith("absent.toml")
    assert isinstance(caught.value.cause, OSError)


def test_default_retry_policy_is_the_documented_schedule(gateway: TomlGateway) -> None:
    assert gateway.retry_delays == (0.1, 0.3, 0.7)
    assert DEFAULT_RETRY_DELAYS == (0.1, 0.3, 0.7)


def test_held_target_retries_then_succeeds(
    gateway: TomlGateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "sync_map.toml"
    path.write_bytes(b"old-bytes")
    sleeps: list[float] = []
    monkeypatch.setattr(atomic_module.time, "sleep", sleeps.append)

    real_replace = os.replace
    calls = {"count": 0}

    def flaky_replace(source, target) -> None:
        calls["count"] += 1
        if calls["count"] <= 2:
            raise PermissionError(13, "held by another program", str(target))
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", flaky_replace)
    gateway.write_atomic(str(path), b"new-bytes")
    assert calls["count"] == 3
    assert sleeps == [0.1, 0.3]
    assert path.read_bytes() == b"new-bytes"
    assert list(tmp_path.glob(".bsp-tmp-*")) == []


def test_failure_keeps_old_bytes_and_reports_attempts(
    gateway: TomlGateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "sync_map.toml"
    path.write_bytes(b"old-bytes")
    sleeps: list[float] = []
    monkeypatch.setattr(atomic_module.time, "sleep", sleeps.append)

    def always_held(source, target) -> None:
        raise PermissionError(13, "held by another program", str(target))

    monkeypatch.setattr(os, "replace", always_held)
    with pytest.raises(StorageError) as caught:
        gateway.write_atomic(str(path), b"new-bytes")
    assert caught.value.code == EXPORT_ATOMIC_REPLACE_FAILED
    assert caught.value.path == str(path)
    assert sleeps == [0.1, 0.3, 0.7]
    assert "4 attempt" in str(caught.value)
    assert path.read_bytes() == b"old-bytes"
    assert list(tmp_path.glob(".bsp-tmp-*")) == []


def test_temp_file_lives_in_the_target_directory(
    gateway: TomlGateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "nested" / "out" / "sync_map.toml"
    target.parent.mkdir(parents=True)
    captured: dict[str, str] = {}
    real_mkstemp = tempfile.mkstemp

    def spy(*args, **kwargs):
        captured["dir"] = kwargs.get("dir", "")
        return real_mkstemp(*args, **kwargs)

    monkeypatch.setattr(atomic_module.tempfile, "mkstemp", spy)
    gateway.write_atomic(str(target), b"payload")
    assert Path(captured["dir"]) == target.parent
    assert target.read_bytes() == b"payload"


def test_fsync_happens_before_replace(
    gateway: TomlGateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    gateway.write_atomic(str(tmp_path / "sync_map.toml"), b"data")
    assert events == ["fsync", "replace"]


def test_binary_payload_round_trips(gateway: TomlGateway, tmp_path: Path) -> None:
    payload = bytes(range(256))
    path = tmp_path / "sync_map.toml"
    gateway.write_atomic(str(path), payload)
    assert path.read_bytes() == payload
