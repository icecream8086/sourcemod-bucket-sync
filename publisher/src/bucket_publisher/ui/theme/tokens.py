"""Theme tokens: the only place colours and sizes are defined.

Hex values come from ``prototype/README.md`` section 3 (the design-token table).
``rule``/``rule_strong`` are pre-mixed solid hex: Qt QSS accepts ``rgba()`` but
mixing it over three different paper tones is harder to reason about than a
pre-computed colour, and the pixel result is identical on the paper background.

Font sizes are frozen at the prototype's "Standard" ratio (1.2) and written as
integer pixels; QSS cannot do ``calc()`` (UI-LAYER section 6).
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from enum import StrEnum
from typing import Any

from ...constants import CHROME_HEIGHT, MARGIN_WIDTH, RAIL_ITEM_HEIGHT, RAIL_WIDTH


class ThemeMode(StrEnum):
    """The four entries of the theme menu."""

    SYSTEM = "system"
    DEFAULT = "default"
    DARK = "dark"
    EYE_CARE = "eye-care"

    @classmethod
    def parse(
        cls, value: "str | ThemeMode | None", default: "ThemeMode | None" = None
    ) -> "ThemeMode":
        """Best-effort parse of a QSettings/CLI value; never raises."""
        if default is None:
            default = cls.SYSTEM
        if isinstance(value, cls):
            return value
        if value is None:
            return default
        text = str(value).strip().lower().replace("_", "-")
        aliases = {"eye": cls.EYE_CARE, "eyecare": cls.EYE_CARE, "eye-care": cls.EYE_CARE}
        for mode in cls:
            if mode.value == text:
                return mode
        return aliases.get(text, default)


@dataclass(frozen=True, slots=True)
class ThemeTokens:
    """One resolved visual theme (always concrete - SYSTEM is resolved first)."""

    key: str
    paper: str
    paper_raised: str
    paper_sunk: str
    paper_deep: str
    ink: str
    ink_2: str
    ink_3: str
    ink_4: str
    rule: str
    rule_strong: str
    signal: str
    signal_dark: str
    lime: str
    ok_text: str
    rail_bg: str
    rail_fg: str
    rail_muted: str
    rail_dim: str
    rail_line: str
    rail_grid: str
    rail_active_bg: str
    rail_active_fg: str
    chrome_bg: str
    chrome_line: str
    chrome_fg: str
    status_bg: str
    status_fg: str
    status_muted: str
    toml_bg: str
    focus_ring: str
    # Fixed "Standard" type scale, precomputed to px.
    fs_h1: int = 46
    fs_h2: int = 24
    fs_body: int = 16
    fs_data: int = 13
    fs_small: int = 12
    fs_micro: int = 11
    fs_stamp: int = 10
    fs_nav: int = 15
    fs_brand: int = 17
    # Layout metrics: identical in every theme (switching themes never moves pixels).
    chrome_height: int = CHROME_HEIGHT
    rail_width: int = RAIL_WIDTH
    rail_item_height: int = RAIL_ITEM_HEIGHT
    margin_width: int = MARGIN_WIDTH
    row_height: int = 34
    header_height: int = 36
    scrollbar_w: int = 10
    radius: int = 0

    def as_mapping(self) -> dict[str, Any]:
        """Plain ``dict`` for ``string.Template.substitute``."""
        return {f.name: getattr(self, f.name) for f in fields(self)}


THEMES: dict[str, ThemeTokens] = {
    "default": ThemeTokens(
        key="default",
        paper="#F3F3F3",
        paper_raised="#FAFAFA",
        paper_sunk="#E9E9E9",
        paper_deep="#DCDCDC",
        ink="#1E1E1E",
        ink_2="#383838",
        ink_3="#666666",
        ink_4="#6E6E6E",
        rule="#404040",           # ink @16% over paper
        rule_strong="#666666",    # ink @34% over paper
        signal="#E0532B",
        signal_dark="#A83A16",
        lime="#C7E32E",
        ok_text="#4A530B",
        rail_bg="#E7E7E7",
        rail_fg="#1E1E1E",
        rail_muted="#5C5C5C",
        rail_dim="#666666",
        rail_line="#CBCBCB",
        rail_grid="#0B1E1E1E",
        rail_active_bg="#FFFFFF",
        rail_active_fg="#1E1E1E",
        chrome_bg="#F3F3F3",
        chrome_line="#C9C9C9",
        chrome_fg="#1E1E1E",
        status_bg="#1E1E1E",
        status_fg="#D4D4D4",
        status_muted="#9A9A9A",
        toml_bg="#1E1E1E",
        focus_ring="#E0532B",
    ),
    "dark": ThemeTokens(
        key="dark",
        paper="#1E1E1E",
        paper_raised="#252526",
        paper_sunk="#2D2D2D",
        paper_deep="#383838",
        ink="#D4D4D4",
        ink_2="#C2C2C2",
        ink_3="#9A9A9A",
        ink_4="#8C8C8C",
        rule="#3B3B3B",           # ink @16% over paper
        rule_strong="#626262",    # ink @32% over paper
        signal="#E0532B",
        signal_dark="#FF9166",
        lime="#C7E32E",
        ok_text="#D6ED66",
        rail_bg="#181818",
        rail_fg="#D4D4D4",
        rail_muted="#9A9A9A",
        rail_dim="#8A8A8A",
        rail_line="#303030",
        rail_grid="#0DF1EBDD",
        rail_active_bg="#2D2D2D",
        rail_active_fg="#F0F0F0",
        chrome_bg="#252526",
        chrome_line="#3C3C3C",
        chrome_fg="#D4D4D4",
        status_bg="#111111",
        status_fg="#D4D4D4",
        status_muted="#8C8C8C",
        toml_bg="#141414",
        focus_ring="#FF9166",
    ),
    "eye-care": ThemeTokens(
        key="eye-care",
        paper="#F1EBDD",
        paper_raised="#F7F2E6",
        paper_sunk="#E9E1CF",
        paper_deep="#DED3BB",
        ink="#171610",
        ink_2="#3A382D",
        ink_3="#6B6757",
        ink_4="#75705E",
        rule="#3C3A33",           # ink @17% over paper
        rule_strong="#66635A",    # ink @36% over paper
        signal="#E0532B",
        signal_dark="#B43D1B",
        lime="#C7E32E",
        ok_text="#47520F",
        rail_bg="#14140F",
        rail_fg="#F1EBDD",
        rail_muted="#A29B87",
        rail_dim="#746F5F",
        rail_line="#35342E",
        rail_grid="#0DF1EBDD",
        rail_active_bg="#F1EBDD",
        rail_active_fg="#171610",
        chrome_bg="#F6F1E5",
        chrome_line="#3A382D",
        chrome_fg="#171610",
        status_bg="#14140F",
        status_fg="#F1EBDD",
        status_muted="#A29B87",
        toml_bg="#16150F",
        focus_ring="#E0532B",
    ),
}


def system_color_scheme() -> str:
    """``"dark"``/``"light"`` from ``QStyleHints.colorScheme()``, ``"light"`` if unknown.

    Falls back to light when no QGuiApplication exists (unit tests without a
    platform plugin) or the Qt version predates ``colorScheme`` (< 6.5).
    """
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication
    except ImportError:  # pragma: no cover - Qt is a hard dependency in practice
        return "light"
    if QGuiApplication.instance() is None:
        return "light"
    hints = QGuiApplication.styleHints()
    if hints is None or not hasattr(hints, "colorScheme"):
        return "light"
    scheme = hints.colorScheme()
    if scheme == Qt.ColorScheme.Dark:
        return "dark"
    return "light"


def resolve_system() -> ThemeMode:
    """Map the OS colour scheme onto a concrete theme mode."""
    return ThemeMode.DARK if system_color_scheme() == "dark" else ThemeMode.DEFAULT


def resolve_mode(mode: "ThemeMode | str") -> ThemeMode:
    """Resolve ``SYSTEM`` to the concrete light/dark mode; pass others through."""
    mode = ThemeMode.parse(mode)
    return resolve_system() if mode is ThemeMode.SYSTEM else mode


#: Prototype type-scale presets relative to standard (HTML: 1.125 / 1.2 / 1.25).
FONT_SCALES: dict[str, float] = {
    "compact": 1.125 / 1.2,
    "standard": 1.0,
    "comfortable": 1.25 / 1.2,
}


def normalize_font_scale(value: object) -> str:
    text = str(value or "standard").strip().lower()
    return text if text in FONT_SCALES else "standard"


def scaled_tokens(tokens: ThemeTokens, scale: str = "standard") -> ThemeTokens:
    """Apply the prototype type-scale factor to every px font token."""
    factor = FONT_SCALES[normalize_font_scale(scale)]
    if factor == 1.0:
        return tokens
    names = (
        "fs_h1",
        "fs_h2",
        "fs_body",
        "fs_data",
        "fs_small",
        "fs_micro",
        "fs_stamp",
        "fs_nav",
        "fs_brand",
    )
    return replace(
        tokens,
        **{
            name: max(9, int(round(getattr(tokens, name) * factor)))
            for name in names
        },
    )


def tokens_for(mode: "ThemeMode | str | None") -> ThemeTokens:
    """Concrete tokens for a mode (SYSTEM resolved via the platform hint)."""
    resolved = resolve_mode(mode if mode is not None else ThemeMode.SYSTEM)
    return THEMES.get(resolved.value, THEMES["default"])


def palette_for(tokens: ThemeTokens):
    """QPalette matching the tokens, so native menus/tooltips follow the theme."""
    from PySide6.QtGui import QColor, QPalette

    palette = QPalette()
    paper = QColor(tokens.paper)
    raised = QColor(tokens.paper_raised)
    sunk = QColor(tokens.paper_sunk)
    ink = QColor(tokens.ink)
    signal = QColor(tokens.signal)

    palette.setColor(QPalette.ColorRole.Window, paper)
    palette.setColor(QPalette.ColorRole.WindowText, ink)
    palette.setColor(QPalette.ColorRole.Base, raised)
    palette.setColor(QPalette.ColorRole.AlternateBase, sunk)
    palette.setColor(QPalette.ColorRole.Text, ink)
    palette.setColor(QPalette.ColorRole.Button, sunk)
    palette.setColor(QPalette.ColorRole.ButtonText, ink)
    palette.setColor(QPalette.ColorRole.ToolTipBase, raised)
    palette.setColor(QPalette.ColorRole.ToolTipText, ink)
    palette.setColor(QPalette.ColorRole.Highlight, signal)
    palette.setColor(QPalette.ColorRole.HighlightedText, raised)
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(tokens.ink_3))
    return palette
