"""QSS rendering: ``resources/style.qss.tmpl`` + ``string.Template``.

``str.format`` is never used: QSS contains braces (``QFrame { ... }``) and the
two syntaxes fight. ``safe_substitute`` keeps a forgotten placeholder visible
(and the test asserts no ``$`` survives) instead of raising at runtime.
"""

from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from string import Template

from ...foundation.paths import qss_template_path
from .tokens import ThemeTokens

logger = logging.getLogger(__name__)

# Bahnschrift is a Windows system font and must not be redistributed; we only
# reference it by family name and fall back to Segoe UI. Cascadia Mono is OFL.
UI_FONT_CANDIDATES = ("Bahnschrift", "Segoe UI Semibold", "Segoe UI", "Microsoft YaHei UI")
MONO_FONT_CANDIDATES = ("Cascadia Mono", "Consolas", "DejaVu Sans Mono", "Courier New")


def default_template_path() -> Path:
    """Package/wheel/frozen resource path, resolved by the shared path layer."""
    return qss_template_path()


def fragments_dir(template_path: Path | None = None) -> Path:
    """Per-view QSS fragments live next to the base template (``styles/*.qss.tmpl``).

    Splitting styles by page keeps parallel work conflict-free: each page owner
    edits only ``resources/styles/<page>.qss.tmpl`` while the base file owns the
    shell. Fragments are concatenated in filename order after the base, so a
    fragment may override a base selector intentionally.
    """
    path = Path(template_path) if template_path is not None else default_template_path()
    return path.parent / "styles"


def load_stylesheet_text(template_path: Path | None = None) -> str:
    """Base template + every ``styles/*.qss.tmpl`` fragment, in filename order."""
    path = Path(template_path) if template_path is not None else default_template_path()
    parts = [path.read_text(encoding="utf-8")]
    directory = fragments_dir(path)
    if directory.is_dir():
        parts.extend(
            fragment.read_text(encoding="utf-8")
            for fragment in sorted(directory.glob("*.qss.tmpl"))
        )
    return "\n\n".join(parts)


@lru_cache(maxsize=1)
def _installed_families() -> tuple[str, ...]:
    """Font families known to the platform, or an empty tuple without a QGuiApplication."""
    try:
        from PySide6.QtGui import QFontDatabase, QGuiApplication
    except ImportError:  # pragma: no cover
        return ()
    if QGuiApplication.instance() is None:
        return ()
    try:
        return tuple(QFontDatabase.families())
    except Exception:  # pragma: no cover - platform plugin problems
        logger.debug("could not enumerate font families", exc_info=True)
        return ()


def resolve_font_family(candidates: tuple[str, ...], fallback: str) -> str:
    """First installed family from ``candidates``; ``fallback`` when none is (usable)."""
    families = _installed_families()
    if not families:
        return candidates[0]
    lowered = {name.casefold() for name in families}
    for candidate in candidates:
        if candidate.casefold() in lowered:
            return candidate
    return fallback


def font_mapping() -> dict[str, str]:
    """Template values for ``$font_ui`` / ``$font_mono``."""
    return {
        "font_ui": resolve_font_family(UI_FONT_CANDIDATES, "Segoe UI"),
        "font_mono": resolve_font_family(MONO_FONT_CANDIDATES, "Consolas"),
    }


def render_qss(tokens: ThemeTokens, template_path: Path | None = None) -> str:
    """Render the stylesheet for ``tokens``.

    Raises ``FileNotFoundError`` when the template is missing - a broken
    installation must be loud at startup, not silently unstyled.
    """
    path = Path(template_path) if template_path is not None else default_template_path()
    text = load_stylesheet_text(path)
    values: dict[str, object] = dict(tokens.as_mapping())
    values.update(font_mapping())
    return Template(text).safe_substitute(values)


def unresolved_placeholders(template_text: str) -> list[str]:
    """Placeholders the template declares that no token/font value provides.

    Empty for a healthy build; surfaced by tests so a renamed token cannot ship
    as a literal ``$paper`` inside the stylesheet.
    """
    available = set(ThemeTokens.__dataclass_fields__) | {"font_ui", "font_mono"}
    return sorted(set(Template(template_text).get_identifiers()) - available)


__all__ = [
    "MONO_FONT_CANDIDATES",
    "UI_FONT_CANDIDATES",
    "default_template_path",
    "font_mapping",
    "fragments_dir",
    "load_stylesheet_text",
    "render_qss",
    "resolve_font_family",
    "unresolved_placeholders",
]
