"""Pure presentation formatting shared by views and table models.

No widgets, no Qt: these helpers are unit-testable and keep every page from
growing its own copy of ``format_bytes`` / ``short_sha`` / middle elision.
"""

from __future__ import annotations

EM_DASH = "—"
_SIZE_UNITS: tuple[tuple[str, int], ...] = (
    ("GiB", 1024**3),
    ("MiB", 1024**2),
    ("KiB", 1024),
)


def format_bytes(value: object, *, unknown: str = EM_DASH) -> str:
    """Human size (``12.4 MiB``); ``unknown`` for ``None``/unparsable input."""
    if value is None:
        return unknown
    try:
        size = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return unknown
    if size < 0:
        return unknown
    for unit, factor in _SIZE_UNITS:
        if size >= factor:
            return f"{size / factor:.1f} {unit}"
    return f"{size} B"


def short_sha(value: str | None, *, head: int = 8, tail: int = 4) -> str:
    """Middle-shortened digest (``9f2c4d0b…8e0f``); ``—`` when absent."""
    if not value:
        return EM_DASH
    if len(value) <= head + tail:
        return value
    return f"{value[:head]}…{value[-tail:]}"


def elide_middle(text: str, limit: int, *, unknown: str = EM_DASH) -> str:
    """Character-level middle elision; never widens a fixed-width column."""
    if not text:
        return unknown
    if limit <= 1 or len(text) <= limit:
        return text
    if limit <= 3:
        return "…"
    left = (limit - 1) // 2
    right = limit - 1 - left
    return f"{text[:left]}…{text[-right:]}"


__all__ = ["EM_DASH", "elide_middle", "format_bytes", "short_sha"]
