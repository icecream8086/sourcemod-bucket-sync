"""Circuit breaker and exception-isolating invocation guard (section 7.2/7.3).

Two separate jobs, deliberately in one module because they share the counters:

* :class:`Breaker` — per-plugin counters. Consecutive **3 timeouts** or
  consecutive **5 exceptions** quarantine the plugin for the rest of the run
  and write ``reason="crash"`` into ``state.toml``. A manual re-enable from the
  diagnostics page clears ``failure_count`` without a restart.
* :class:`GuardedInvoker` — the ``_invoke`` wrapper from the contract: a
  non-reentrant per-plugin lock plus a same-thread/same-kind in-flight set
  (an ``RLock`` would always succeed for the thread that already holds it, so
  reentry would go undetected), plugin exceptions swallowed into
  ``plugin.error.handler_raised``, ``KeyboardInterrupt``/``SystemExit`` re-raised
  so process-level signals keep working, and elapsed time recorded for the
  50 ms target / 200 ms warning budget.

Counting is per **plugin**, not per handler: alternating failures in two
handlers still mean "the author's code does not work on this machine".
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Callable

from .diagnostics import Codes, DiagnosticSink

TARGET_MS = 50
WARN_MS = 200
TIMEOUT_STREAK = 3
EXCEPTION_STREAK = 5


@dataclass(frozen=True, slots=True)
class BreakerState:
    """Counters for one plugin; mirrors what the diagnostics page shows."""

    plugin_id: str
    failure_count: int = 0
    exception_streak: int = 0
    timeout_streak: int = 0
    reentry_count: int = 0
    tripped: bool = False
    last_error: str | None = None
    last_scope: str = ""
    last_elapsed_ms: int = 0

    @property
    def reason(self) -> str:
        """``state.toml`` reason for a shutdown write."""
        return "crash" if self.tripped else "ok"


@dataclass(frozen=True, slots=True)
class ElapsedOutcome:
    """What one timed call told the breaker."""

    elapsed_ms: int
    over_target: bool
    over_budget: bool
    timeout_streak: int
    tripped: bool


class Breaker:
    """Per-plugin circuit breaker with injectable clock for deterministic tests."""

    def __init__(
        self,
        *,
        timeout_streak: int = TIMEOUT_STREAK,
        exception_streak: int = EXCEPTION_STREAK,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._timeout_limit = max(1, int(timeout_streak))
        self._exception_limit = max(1, int(exception_streak))
        self._clock = clock or time.monotonic
        self._states: dict[str, BreakerState] = {}
        self._lock = threading.Lock()

    # -- state -----------------------------------------------------------

    def state(self, plugin_id: str) -> BreakerState:
        with self._lock:
            return self._states.get(plugin_id, BreakerState(plugin_id))

    def tripped(self, plugin_id: str) -> bool:
        return self.state(plugin_id).tripped

    @property
    def tripped_ids(self) -> frozenset[str]:
        with self._lock:
            return frozenset(
                plugin_id for plugin_id, state in self._states.items() if state.tripped
            )

    def _replace(self, plugin_id: str, **changes: Any) -> BreakerState:
        current = self._states.get(plugin_id, BreakerState(plugin_id))
        updated = replace(current, **changes)
        self._states[plugin_id] = updated
        return updated

    # -- recording -------------------------------------------------------

    def record_success(self, plugin_id: str, scope: str = "") -> BreakerState:
        """A clean call breaks the exception streak (timeouts are counted apart).

        ``failure_count`` stays as the window total; only the *consecutive*
        counters reset, which is what the thresholds in section 7.2 compare.
        """
        with self._lock:
            current = self._states.get(plugin_id, BreakerState(plugin_id))
            return self._replace(
                plugin_id,
                exception_streak=0,
                last_scope=scope or current.last_scope,
            )

    def record_failure(
        self,
        plugin_id: str,
        scope: str,
        exc: BaseException | None = None,
        *,
        code: str = Codes.HANDLER_RAISED,
    ) -> BreakerState:
        """Count one exception; quarantine at the configured streak."""
        with self._lock:
            current = self._states.get(plugin_id, BreakerState(plugin_id))
            failures = current.failure_count + 1
            streak = current.exception_streak + 1
            tripped = current.tripped or streak >= self._exception_limit
            return self._replace(
                plugin_id,
                failure_count=failures,
                exception_streak=streak,
                tripped=tripped,
                last_error=code,
                last_scope=scope,
            )

    def record_timeout(self, plugin_id: str, scope: str, elapsed_s: float) -> BreakerState:
        """Count one over-budget call; quarantine at the timeout streak."""
        with self._lock:
            current = self._states.get(plugin_id, BreakerState(plugin_id))
            streak = current.timeout_streak + 1
            tripped = current.tripped or streak >= self._timeout_limit
            return self._replace(
                plugin_id,
                failure_count=current.failure_count + 1,
                timeout_streak=streak,
                tripped=tripped,
                last_error=Codes.HANDLER_BUDGET,
                last_scope=scope,
                last_elapsed_ms=int(elapsed_s * 1000),
            )

    def record_elapsed(self, plugin_id: str, scope: str, elapsed_s: float) -> ElapsedOutcome:
        """Classify one call duration and feed the timeout streak."""
        elapsed_ms = int(elapsed_s * 1000)
        over_target = elapsed_ms > TARGET_MS
        over_budget = elapsed_ms > WARN_MS
        if over_budget:
            state = self.record_timeout(plugin_id, scope, elapsed_s)
        else:
            with self._lock:
                # A fast call breaks the consecutive-timeout streak; a slow one
                # extends it, whether or not it returned a value.
                state = self._replace(plugin_id, timeout_streak=0, last_elapsed_ms=elapsed_ms)
        return ElapsedOutcome(
            elapsed_ms=elapsed_ms,
            over_target=over_target,
            over_budget=over_budget,
            timeout_streak=state.timeout_streak,
            tripped=state.tripped,
        )

    def record_reentry(self, plugin_id: str, scope: str) -> BreakerState:
        with self._lock:
            current = self._states.get(plugin_id, BreakerState(plugin_id))
            return self._replace(
                plugin_id,
                reentry_count=current.reentry_count + 1,
                last_scope=scope or current.last_scope,
            )

    def reset(self, plugin_id: str) -> BreakerState:
        """Manual re-enable: clear ``failure_count`` and the run-time trip."""
        with self._lock:
            state = BreakerState(plugin_id)
            self._states[plugin_id] = state
            return state

    def forget(self, plugin_id: str) -> None:
        with self._lock:
            self._states.pop(plugin_id, None)

    def snapshot(self) -> tuple[BreakerState, ...]:
        with self._lock:
            return tuple(sorted(self._states.values(), key=lambda s: s.plugin_id))


class GuardedInvoker:
    """Executes plugin callbacks so a plugin bug never escapes into the host.

    Used by the host for every synchronous extension call and every event
    handler; ``guarded()`` is the UI-side alias mentioned by the contract.
    """

    def __init__(
        self,
        breaker: Breaker,
        sink: DiagnosticSink,
        *,
        clock: Callable[[], float] | None = None,
        on_trip: Callable[[BreakerState], None] | None = None,
    ) -> None:
        self._breaker = breaker
        self._sink = sink
        self._clock = clock or time.monotonic
        self._on_trip = on_trip
        self._locks: dict[str, threading.Lock] = {}
        # Reentry is "same thread, same kind already in flight" (section 7.2).
        # Concurrent calls from *different* threads are the documented norm, so
        # the thread id is part of the key; the host never serialises by plugin.
        self._in_flight: set[tuple[int, str, str]] = set()
        self._guard = threading.Lock()
        self._tripped_notified: set[str] = set()

    def _lock_for(self, plugin_id: str) -> threading.Lock:
        with self._guard:
            lock = self._locks.get(plugin_id)
            if lock is None:
                lock = threading.Lock()
                self._locks[plugin_id] = lock
            return lock

    def invoke(
        self,
        plugin_id: str,
        kind: Any,
        scope: str,
        fn: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any | None:
        """Run ``fn`` under the guard; ``None`` means "no result, do not crash"."""
        kind_name = kind if isinstance(kind, str) else getattr(kind, "__name__", str(kind))
        key = (threading.get_ident(), plugin_id, kind_name)
        lock = self._lock_for(plugin_id)
        with lock:
            if key in self._in_flight:
                self._sink.emit(
                    plugin_id,
                    "warning",
                    Codes.EVENT_REENTRY,
                    params={"scope": scope, "kind": kind_name},
                    scope=scope,
                )
                self._breaker.record_reentry(plugin_id, scope)
                return None
            self._in_flight.add(key)
        started = self._clock()
        failed = False
        try:
            result = fn(*args, **kwargs)
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as exc:  # plugin bugs never escape the host
            failed = True
            state = self._breaker.record_failure(plugin_id, scope, exc)
            self._sink.emit_exception(
                plugin_id,
                Codes.HANDLER_RAISED,
                exc,
                scope=scope,
            )
            self._maybe_notify_trip(state)
            return None
        finally:
            with lock:
                self._in_flight.discard(key)
            if not failed:
                self._breaker.record_success(plugin_id, scope)
            elapsed = self._clock() - started
            outcome = self._breaker.record_elapsed(plugin_id, scope, elapsed)
            if outcome.over_budget:
                self._sink.emit(
                    plugin_id,
                    "warning",
                    Codes.HANDLER_BUDGET,
                    params={"scope": scope, "ms": outcome.elapsed_ms},
                    scope=scope,
                )
            self._maybe_notify_trip(self._breaker.state(plugin_id))
        return result

    # Alias name used by the UI side of the contract (section 11).
    guarded = invoke

    def _maybe_notify_trip(self, state: BreakerState) -> None:
        if not state.tripped or state.plugin_id in self._tripped_notified:
            return
        self._tripped_notified.add(state.plugin_id)
        self._sink.emit(
            state.plugin_id,
            "error",
            Codes.BREAKER_TRIPPED,
            params={
                "failure_count": state.failure_count,
                "last_error": state.last_error or "",
            },
            scope=state.last_scope or "breaker",
        )
        if self._on_trip is not None:
            try:
                self._on_trip(state)
            except Exception:  # pragma: no cover - host callback, never plugin code
                pass


__all__ = [
    "Breaker",
    "BreakerState",
    "ElapsedOutcome",
    "EXCEPTION_STREAK",
    "GuardedInvoker",
    "TARGET_MS",
    "TIMEOUT_STREAK",
    "WARN_MS",
]
