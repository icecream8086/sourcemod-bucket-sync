"""Configuration ports.

Business configuration lives in ``data_dir/config.toml`` (``ConfigStore``);
UI preferences live in ``data_dir/ui.toml`` (``UiSettings``). Neither is a table
and neither is written by anything outside its adapter (ADR-019).

Missing keys fall back to the dataclass defaults below. A broken file is *never*
overwritten: the adapter returns defaults, keeps the bytes and emits
``config.invalid`` to the log; the settings page shows the path.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Mapping, Protocol

MIB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class UploadSettings:
    """``config.toml [upload]``; defaults are UPLOAD-PIPELINE appendix A."""

    single_put_threshold: int = 48 * MIB
    part_size: int = 48 * MIB
    max_parts: int = 10_000
    max_parts_in_flight: int = 4
    max_concurrent_jobs: int = 1
    retry_base: float = 0.5
    retry_cap: float = 20.0
    max_attempts_per_part: int = 4
    circuit_failures: int = 5
    job_retry_budget: int = 50
    connect_timeout: float = 5.0
    read_timeout_floor: float = 120.0
    session_ttl: int = 7 * 24 * 3600
    progress_hz: float = 10.0

    def read_timeout_for(self, part_size: int) -> float:
        """Pure function from appendix A; the engine never hard-codes it."""
        seconds = max(part_size * 8 / 1_000_000 + 30.0, self.read_timeout_floor)
        return float(seconds)


@dataclass(frozen=True, slots=True)
class ProbeSettings:
    """``config.toml [probe]`` caching policy."""

    cache_success: int = 7 * 24 * 3600
    cache_failure: int = 3600
    probe_version: int = 1


@dataclass(frozen=True, slots=True)
class ExportSettings:
    """``config.toml [export]``: default folder and the last successful export."""

    default_dir: str = ""
    last_path: str | None = None
    last_sha256: str | None = None
    last_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AppConfig:
    """Immutable snapshot of one ``config.toml`` read."""

    active_profile_id: int | None = None
    upload: UploadSettings = field(default_factory=UploadSettings)
    probe: ProbeSettings = field(default_factory=ProbeSettings)
    export: ExportSettings = field(default_factory=ExportSettings)
    config_version: int = 1

    def with_active_profile(self, profile_id: int | None) -> "AppConfig":
        return replace(self, active_profile_id=profile_id)


@dataclass(frozen=True, slots=True)
class UiPreferences:
    """``ui.toml`` snapshot (ADR-019: no QSettings, no DB)."""

    language: str = "zh-CN"
    theme: str = "system"
    motion: str = "system"
    window_geometry: str | None = None
    window_state: str | None = None
    rail_collapsed: bool = False
    onboarding_done: bool = False
    column_widths: Mapping[str, int] = field(default_factory=dict)


class ConfigStore(Protocol):
    """Business configuration adapter (atomic replace, unknown keys preserved)."""

    def load(self) -> AppConfig: ...

    def save(self, config: AppConfig) -> None: ...

    def set_active_profile(self, profile_id: int | None) -> None: ...

    def set_export_result(self, *, path: str, sha256: str, at: datetime) -> None: ...

    def path(self) -> str: ...


class UiSettings(Protocol):
    """UI preference adapter (atomic replace, unknown keys preserved)."""

    def load(self) -> UiPreferences: ...

    def save(self, preferences: UiPreferences) -> None: ...

    def path(self) -> str: ...
