"""Plugin diagnostics: frozen records plus the collector the host writes into.

PLUGIN-CONTRACT section 13 fixes the field set; this module is the executable
copy. Two rules are load-bearing:

* ``detail`` and ``message`` are redacted *before* they are stored (section
  9.4) — a diagnostic is never allowed to echo a secret.
* ``traceback`` stays ``None`` unless ``BSP_DEV=1``; the diagnostics file that
  the UI exports must never contain a stack trace.

Codes are stable English i18n keys (``plugin.error.manifest.bad_id``): the UI
localizes by ``code`` and treats ``params`` as data, so no user-visible English
sentence is built here.
"""

from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Callable, Literal

from ..plugin_api import REDACTED, redact

Severity = Literal["ok", "info", "warning", "error"]

#: Same ``plugin_id + code`` pairs inside this window collapse into one record
#: with an increasing ``counted`` (PLUGIN-CONTRACT section 7, table row
#: ``PluginDiagnostic``: "1 s 内合并").
MERGE_WINDOW_S = 1.0

_PLUGIN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")


class Codes:
    """Stable diagnostic codes (grep-able English keys, never translated)."""

    # manifest (section 3)
    MANIFEST_BAD_TOML = "plugin.error.manifest.bad_toml"
    MANIFEST_MISSING_FIELD = "plugin.error.manifest.missing_field"
    MANIFEST_BAD_ID = "plugin.error.manifest.bad_id"
    MANIFEST_BAD_VERSION = "plugin.error.manifest.bad_version"
    MANIFEST_API_TOO_NEW = "plugin.error.manifest.api_too_new"
    MANIFEST_API_TOO_OLD = "plugin.error.manifest.api_too_old"
    APP_TOO_OLD = "plugin.error.app_too_old"
    MANIFEST_ENTRY_MISSING = "plugin.error.manifest.entry_missing"
    MANIFEST_UNKNOWN_CAPABILITY = "plugin.error.manifest.unknown_capability"
    MANIFEST_UNKNOWN_PERMISSION = "plugin.error.manifest.unknown_permission"
    MANIFEST_BAD_LOCALE = "plugin.error.manifest.bad_locale"
    MANIFEST_BAD_PRIORITY = "plugin.error.manifest.bad_priority"
    MANIFEST_BAD_KEY = "plugin.error.manifest.bad_key"
    MANIFEST_DUPLICATE_ID = "plugin.error.manifest.duplicate_id"
    MANIFEST_MISMATCH = "plugin.error.manifest.mismatch"
    MANIFEST_DUPLICATE_CAPABILITY = "plugin.warn.manifest.duplicate_capability"

    # integrity (section 3) and host state (section 4)
    INTEGRITY = "plugin.error.integrity"
    STATE_CORRUPT = "plugin.error.state_corrupt"
    STATE_INVALID_ENTRY = "plugin.warn.state_invalid_entry"

    # import / registration / lifecycle (sections 2.1, 5, 6)
    IMPORT_FAILED = "plugin.error.import_failed"
    IMPORT_SIDE_EFFECT = "plugin.error.import_side_effect"
    CONTRACT_MISMATCH = "plugin.error.contract_mismatch"
    CREDENTIAL_BYPASS = "plugin.error.credential_bypass"
    REGISTRATION_CLOSED = "plugin.error.registration_closed"
    ACTIVATE_FAILED = "plugin.error.activate_failed"
    DEACTIVATE_FAILED = "plugin.error.deactivate_failed"

    # runtime guard rails (section 7)
    HANDLER_RAISED = "plugin.error.handler_raised"
    HANDLER_BUDGET = "plugin.error.handler_budget"
    EVENT_REENTRY = "plugin.error.event_reentry"
    BREAKER_TRIPPED = "plugin.error.breaker_tripped"
    PLUGIN_ENABLED = "plugin.ok.enabled"
    SETTINGS_SECRET_FIELD = "plugin.error.settings.secret_field"

    # discovery (section 4)
    DISCOVERY_ROOT_MISSING = "plugin.info.discovery_root_missing"
    ENTRY_POINT_DEV = "plugin.info.entry_point_dev"
    DISABLED_SKIPPED = "plugin.info.disabled_skipped"


@dataclass(frozen=True, slots=True)
class PluginDiagnostic:
    """One diagnostic record; the field set is frozen by section 13."""

    plugin_id: str = "host"
    severity: Severity = "info"
    code: str = ""
    message: str = ""
    detail: str | None = None
    scope: str = ""
    timestamp: str = ""
    counted: int = 1
    traceback: str | None = None

    def with_count(self, counted: int) -> "PluginDiagnostic":
        return replace(self, counted=counted)


def _iso_utc(timestamp: float) -> str:
    """ISO-8601 UTC with millisecond precision and a ``Z`` suffix."""
    return (
        datetime.fromtimestamp(timestamp, tz=timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _dev_mode() -> bool:
    return os.environ.get("BSP_DEV", "") == "1"


def render_message(code: str, params: dict[str, object] | None) -> str:
    """``code`` plus sorted ``k=v`` pairs: data, not a translated sentence."""
    if not params:
        return code
    rendered = " ".join(f"{key}={params[key]}" for key in sorted(params))
    return f"{code} {rendered}"


class DiagnosticSink:
    """Collects :class:`PluginDiagnostic` records for one host run.

    The sink is deliberately dependency-free (no Qt, no logging handler): the
    UI, the ``plugin-diagnostics.jsonl`` writer and the loader all read it.
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        dev_mode: bool | None = None,
    ) -> None:
        self._clock = clock or time.time
        self._dev_mode = _dev_mode() if dev_mode is None else dev_mode
        self._records: list[PluginDiagnostic] = []
        self._last_index: dict[tuple[str, str], int] = {}
        self._last_ts: dict[tuple[str, str], float] = {}

    # -- writing ---------------------------------------------------------

    def emit(
        self,
        plugin_id: str,
        severity: Severity,
        code: str,
        *,
        message: str | None = None,
        detail: str | None = None,
        scope: str = "",
        params: dict[str, object] | None = None,
        traceback: str | None = None,
    ) -> PluginDiagnostic:
        """Record one diagnostic, collapsing repeats inside the merge window."""
        safe_id = plugin_id if _PLUGIN_ID_RE.match(plugin_id or "") else "host"
        text = render_message(code, params) if message is None else message
        diagnostic = PluginDiagnostic(
            plugin_id=safe_id,
            severity=severity,
            code=code,
            message=redact(text or code),
            detail=None if detail is None else redact(detail),
            scope=scope,
            timestamp=_iso_utc(self._now()),
            counted=1,
            traceback=traceback if self._dev_mode else None,
        )
        now = self._now()
        key = (safe_id, code)
        last_index = self._last_index.get(key)
        last_ts = self._last_ts.get(key)
        if (
            last_index is not None
            and last_ts is not None
            and now - last_ts <= MERGE_WINDOW_S
            and last_index < len(self._records)
        ):
            merged = replace(
                diagnostic,
                counted=self._records[last_index].counted + 1,
            )
            self._records[last_index] = merged
            self._last_ts[key] = now
            return merged
        self._records.append(diagnostic)
        self._last_index[key] = len(self._records) - 1
        self._last_ts[key] = now
        return diagnostic

    def emit_exception(
        self,
        plugin_id: str,
        code: str,
        exc: BaseException,
        *,
        scope: str = "",
    ) -> PluginDiagnostic:
        """Record an exception; the traceback is kept only under ``BSP_DEV=1``."""
        trace = None
        if self._dev_mode:
            import traceback as _traceback

            trace = "".join(
                _traceback.format_exception(type(exc), exc, exc.__traceback__)
            )
        return self.emit(
            plugin_id,
            "error",
            code,
            detail=f"{type(exc).__name__}: {exc}",
            scope=scope,
            params={"exc": type(exc).__name__},
            traceback=trace,
        )

    # -- reading ---------------------------------------------------------

    def diagnostics(self) -> tuple[PluginDiagnostic, ...]:
        return tuple(self._records)

    def records_for(self, plugin_id: str) -> tuple[PluginDiagnostic, ...]:
        return tuple(d for d in self._records if d.plugin_id == plugin_id)

    def has(self, code: str, *, plugin_id: str | None = None) -> bool:
        return any(
            d.code == code and (plugin_id is None or d.plugin_id == plugin_id)
            for d in self._records
        )

    def codes(self) -> tuple[str, ...]:
        seen: list[str] = []
        for diagnostic in self._records:
            if diagnostic.code not in seen:
                seen.append(diagnostic.code)
        return tuple(seen)

    def count(self, code: str) -> int:
        return sum(d.counted for d in self._records if d.code == code)

    def last(self, code: str | None = None) -> PluginDiagnostic | None:
        for diagnostic in reversed(self._records):
            if code is None or diagnostic.code == code:
                return diagnostic
        return None

    def clear(self) -> None:
        self._records.clear()
        self._last_index.clear()
        self._last_ts.clear()

    # -- internals -------------------------------------------------------

    def _now(self) -> float:
        try:
            return float(self._clock())
        except Exception:  # pragma: no cover - defensive, clocks are injected
            return 0.0


__all__ = [
    "Codes",
    "DiagnosticSink",
    "PluginDiagnostic",
    "Severity",
    "REDACTED",
    "MERGE_WINDOW_S",
    "render_message",
]
