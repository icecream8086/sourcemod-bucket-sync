"""Project configuration (``recon.toml``) and defaults.

CLI flags override every value here.  The file is optional: without it the
tool only needs ``--module``.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

FAIL_ON_VALUES: tuple[str, ...] = ("error", "warning", "info", "none")

# Action names must contain at least one dotted segment.  Per-component
# conventions are enforced by the naming checks, not by this regex.
DEFAULT_ACTION_PATTERN = r"^[A-Za-z_]\w*(\.[A-Za-z_]\w*)+$"


class ConfigError(ValueError):
    """Raised when ``recon.toml`` is malformed."""


@dataclass(frozen=True)
class Config:
    modules: tuple[str, ...] = ()
    fail_on: str = "error"
    z3_timeout_ms: int = 5000
    action_pattern: str = DEFAULT_ACTION_PATTERN
    ignore_codes: tuple[str, ...] = ()
    source: str | None = None


def _string_list(value: object, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"[recon].{key} must be a list of strings")
    return tuple(value)


def load_config(path: str | Path) -> Config:
    """Read ``[recon]`` from a TOML file."""

    target = Path(path)
    try:
        raw = tomllib.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read config {target}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {target}: {exc}") from exc

    recon = raw.get("recon", {})
    if not isinstance(recon, dict):
        raise ConfigError("[recon] must be a table")

    modules = _string_list(recon.get("modules"), "modules")
    fail_on = recon.get("fail_on", "error")
    if not isinstance(fail_on, str) or fail_on not in FAIL_ON_VALUES:
        raise ConfigError(f"[recon].fail_on must be one of {FAIL_ON_VALUES}")

    timeout = recon.get("z3_timeout_ms", 5000)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        raise ConfigError("[recon].z3_timeout_ms must be a positive integer")

    naming = recon.get("naming", {})
    if not isinstance(naming, dict):
        raise ConfigError("[recon.naming] must be a table")
    action_pattern = naming.get("action", DEFAULT_ACTION_PATTERN)
    if not isinstance(action_pattern, str) or not action_pattern:
        raise ConfigError("[recon.naming].action must be a non-empty string")

    ignore = recon.get("ignore", {})
    if not isinstance(ignore, dict):
        raise ConfigError("[recon.ignore] must be a table")
    ignore_codes = _string_list(ignore.get("codes"), "ignore.codes")

    return Config(
        modules=modules,
        fail_on=fail_on,
        z3_timeout_ms=timeout,
        action_pattern=action_pattern,
        ignore_codes=ignore_codes,
        source=str(target),
    )
