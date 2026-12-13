"""``data_dir/plugins/state.toml``: the host's only plugin-state location.

PLUGIN-CONTRACT section 4 / ADR-020: enablement, ``failure_count``,
``last_error`` and ``updated_at`` live in a TOML file beside the plugin state
directory — never in the workspace database, never in a plugin's code
directory. Consequences encoded here:

* The file does not reference the catalog, so a missing/corrupt workspace
  database cannot change which plugins load (and deleting the database does not
  lose a user's disable list).
* Writing is ``mkstemp`` in the same directory -> ``fsync`` -> ``os.replace``.
  A crash mid-write leaves the previous bytes intact; the file is never
  truncated in place.
* A syntactically broken file is treated conservatively: every plugin is
  considered disabled for this run and ``plugin.error.state_corrupt`` is
  emitted. The host never guesses "probably enabled".

The module imports the standard library only; in particular it never imports
``sqlite3`` or any infrastructure adapter.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterable, Mapping

from ..plugin_api import STATE_REASONS, redact
from .diagnostics import Codes, DiagnosticSink, PluginDiagnostic

STATE_FILE_NAME = "state.toml"
STATE_TABLE = "plugin"
# ``reason`` vocabulary from section 4 (``STATE_REASONS`` from plugin_api).
# Unknown values are preserved verbatim but flagged, so a future host version
# does not silently rewrite them.

_HEADER = (
    "# data_dir/plugins/state.toml - host-owned plugin state (ADR-020).\n"
    "# Fully isolated from the workspace DB; this is NOT the plugin code\n"
    "# directory (<exe_dir>/plugins/<id>/ is author-delivered and never written).\n"
    "# Written atomically (mkstemp -> fsync -> os.replace); edit only while the app is closed.\n"
)


@dataclass(frozen=True, slots=True)
class PluginState:
    """One ``[[plugin]]`` table (section 4 field table)."""

    id: str
    enabled: bool = True
    reason: str = "ok"
    failure_count: int = 0
    last_error: str | None = None
    updated_at: int = 0

    @property
    def disabled(self) -> bool:
        return not self.enabled


@dataclass(frozen=True, slots=True)
class StateSnapshot:
    """Everything one ``state.toml`` read told the host."""

    states: Mapping[str, PluginState]
    corrupt: bool = False
    diagnostics: tuple[PluginDiagnostic, ...] = ()

    def get(self, plugin_id: str) -> PluginState | None:
        return self.states.get(plugin_id)

    def is_enabled(self, plugin_id: str) -> bool:
        """Corrupt file ⇒ nothing loads (fail closed, section 4)."""
        if self.corrupt:
            return False
        state = self.states.get(plugin_id)
        return True if state is None else state.enabled

    @property
    def disabled_ids(self) -> frozenset[str]:
        if self.corrupt:
            return frozenset(self.states)
        return frozenset(state.id for state in self.states.values() if not state.enabled)

    @property
    def locked_down(self) -> bool:
        """True when a corrupt file forces "all plugins disabled" for this run."""
        return self.corrupt


def _toml_string(value: str) -> str:
    """JSON string escaping is a valid TOML basic-string subset (no ``\\/``)."""
    return json.dumps(value, ensure_ascii=False)


def _render(states: Iterable[PluginState]) -> str:
    ordered = sorted(states, key=lambda state: state.id.encode("utf-8"))
    chunks = [_HEADER]
    for state in ordered:
        chunks.append("\n[[plugin]]\n")
        chunks.append(f"id = {_toml_string(state.id)}\n")
        chunks.append(f"enabled = {'true' if state.enabled else 'false'}\n")
        chunks.append(f"reason = {_toml_string(state.reason)}\n")
        chunks.append(f"failure_count = {int(state.failure_count)}\n")
        if state.last_error is None:
            chunks.append("last_error = \"\"\n")
        else:
            chunks.append(f"last_error = {_toml_string(redact(state.last_error))}\n")
        chunks.append(f"updated_at = {int(state.updated_at)}\n")
    return "".join(chunks)


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    """``mkstemp`` in the target directory -> ``fsync`` -> ``os.replace``."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:  # pragma: no cover - best effort
            pass
        raise


def _coerce_state(entry: Mapping[str, object], sink: DiagnosticSink) -> PluginState | None:
    raw_id = entry.get("id")
    if not isinstance(raw_id, str) or not raw_id:
        sink.emit(
            "host",
            "warning",
            Codes.STATE_INVALID_ENTRY,
            params={"field": "id"},
            scope="state",
        )
        return None
    enabled = entry.get("enabled", True)
    if not isinstance(enabled, bool):
        sink.emit(
            raw_id,
            "warning",
            Codes.STATE_INVALID_ENTRY,
            params={"field": "enabled"},
            scope="state",
        )
        enabled = True
    reason = entry.get("reason", "ok" if enabled else "user_disabled")
    if not isinstance(reason, str) or not reason:
        reason = "ok" if enabled else "user_disabled"
    elif reason not in STATE_REASONS:
        sink.emit(
            raw_id,
            "warning",
            Codes.STATE_INVALID_ENTRY,
            params={"field": "reason", "value": reason},
            scope="state",
        )
    raw_failures = entry.get("failure_count", 0)
    failure_count = raw_failures if isinstance(raw_failures, int) and raw_failures >= 0 else 0
    raw_error = entry.get("last_error")
    if raw_error is None or raw_error == "":
        last_error = None
    elif isinstance(raw_error, str):
        last_error = raw_error
    else:
        last_error = None
    raw_updated = entry.get("updated_at", 0)
    updated_at = raw_updated if isinstance(raw_updated, int) and raw_updated >= 0 else 0
    return PluginState(
        id=raw_id,
        enabled=enabled,
        reason=reason,
        failure_count=failure_count,
        last_error=last_error,
        updated_at=updated_at,
    )


class StateStore:
    """Reader/writer for ``data_dir/plugins/state.toml`` (single host writer)."""

    def __init__(
        self,
        path: str | Path,
        *,
        sink: DiagnosticSink | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._path = Path(path)
        self._sink = sink or DiagnosticSink()
        self._clock = clock or time.time

    # -- construction ----------------------------------------------------

    @classmethod
    def for_data_dir(
        cls,
        data_dir: str | Path,
        *,
        sink: DiagnosticSink | None = None,
        clock: Callable[[], float] | None = None,
    ) -> "StateStore":
        return cls(Path(data_dir) / "plugins" / STATE_FILE_NAME, sink=sink, clock=clock)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def sink(self) -> DiagnosticSink:
        return self._sink

    def bind_sink(self, sink: DiagnosticSink) -> None:
        """Share one diagnostic sink with the loader that owns this store."""
        self._sink = sink

    def now_ms(self) -> int:
        return int(self._clock() * 1000)

    # -- reading ---------------------------------------------------------

    def load(self) -> StateSnapshot:
        """Parse the file; a broken file yields ``corrupt=True`` and no states."""
        if not self._path.is_file():
            return StateSnapshot({})
        try:
            data = tomllib.loads(self._path.read_bytes().decode("utf-8"))
        except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
            diagnostic = self._sink.emit(
                "host",
                "error",
                Codes.STATE_CORRUPT,
                params={"detail": f"{type(exc).__name__}"},
                scope="state",
            )
            return StateSnapshot({}, corrupt=True, diagnostics=(diagnostic,))
        rows = data.get(STATE_TABLE, [])
        if not isinstance(rows, list):
            diagnostic = self._sink.emit(
                "host",
                "error",
                Codes.STATE_CORRUPT,
                params={"detail": "plugin_not_array_of_tables"},
                scope="state",
            )
            return StateSnapshot({}, corrupt=True, diagnostics=(diagnostic,))
        states: dict[str, PluginState] = {}
        for row in rows:
            if not isinstance(row, Mapping):
                self._sink.emit(
                    "host",
                    "warning",
                    Codes.STATE_INVALID_ENTRY,
                    params={"field": "plugin"},
                    scope="state",
                )
                continue
            state = _coerce_state(row, self._sink)
            if state is None:
                continue
            if state.id in states:
                self._sink.emit(
                    state.id,
                    "warning",
                    Codes.STATE_INVALID_ENTRY,
                    params={"field": "id", "reason": "duplicate"},
                    scope="state",
                )
                continue
            states[state.id] = state
        return StateSnapshot(states)

    # -- writing ---------------------------------------------------------

    def save(self, states: Mapping[str, PluginState] | Iterable[PluginState]) -> None:
        """Atomically replace the file with exactly ``states``."""
        values = states.values() if isinstance(states, Mapping) else states
        payload = _render(values).encode("utf-8")
        _atomic_write_bytes(self._path, payload)

    def update(self, state: PluginState) -> StateSnapshot:
        """Merge one state record into the current file and return the result."""
        snapshot = self.load()
        states = dict(snapshot.states)
        stored = replace(state, updated_at=state.updated_at or self.now_ms())
        states[stored.id] = stored
        self.save(states)
        return StateSnapshot(states)

    def set_enabled(
        self,
        plugin_id: str,
        enabled: bool,
        *,
        reason: str | None = None,
        failure_count: int = 0,
        last_error: str | None = None,
    ) -> PluginState:
        """Flip one plugin's enablement (disable wins only after a restart)."""
        resolved_reason = reason or ("ok" if enabled else "user_disabled")
        state = PluginState(
            id=plugin_id,
            enabled=enabled,
            reason=resolved_reason,
            failure_count=failure_count,
            last_error=last_error,
            updated_at=self.now_ms(),
        )
        self.update(state)
        return state

    def disable(self, plugin_id: str, *, reason: str, last_error: str | None = None) -> PluginState:
        """Disable a plugin; the loader calls this with ``reason="crash"``."""
        previous = self.load().get(plugin_id)
        failures = (previous.failure_count + 1) if previous else 1
        return self.set_enabled(
            plugin_id,
            False,
            reason=reason,
            failure_count=failures,
            last_error=last_error,
        )

    def enable(self, plugin_id: str) -> PluginState:
        """Manual re-enable from the diagnostics page: clears ``failure_count``."""
        return self.set_enabled(plugin_id, True, reason="ok", failure_count=0)

    def record_failure(
        self,
        plugin_id: str,
        *,
        failure_count: int,
        last_error: str | None,
        reason: str = "ok",
    ) -> PluginState:
        """Persist a breaker counter without changing enablement."""
        previous = self.load().get(plugin_id)
        state = PluginState(
            id=plugin_id,
            enabled=True if previous is None else previous.enabled,
            reason=reason if reason in STATE_REASONS else "ok",
            failure_count=failure_count,
            last_error=last_error,
            updated_at=self.now_ms(),
        )
        self.update(state)
        return state

    def clear(self) -> None:
        """Remove the file (used by tests and by "reset plugin state")."""
        try:
            self._path.unlink()
        except FileNotFoundError:
            pass


__all__ = [
    "PluginState",
    "STATE_FILE_NAME",
    "STATE_REASONS",
    "STATE_TABLE",
    "StateSnapshot",
    "StateStore",
]
