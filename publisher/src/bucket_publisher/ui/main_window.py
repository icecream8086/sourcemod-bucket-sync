"""MainWindow: window sizing, status bar, theme/language wiring, shutdown.

Top-level widget only - no scrolling here (scrolling lives inside each page and
inside the margin). Geometry restore is deliberately not implemented in M0 so a
stale ``QSettings`` value cannot change the acceptance size.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QSettings, Qt, Signal
from PySide6.QtGui import QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QLabel, QMainWindow, QStatusBar, QWidget

from ..constants import (
    QT_SETTINGS_APP,
    QT_SETTINGS_ORG,
    SETTINGS_KEY_FONT_SCALE,
    SETTINGS_KEY_LANGUAGE,
    SETTINGS_KEY_THEME,
    STATUS_HEIGHT,
    VERSION_LABEL,
    WINDOW_DEFAULT_HEIGHT,
    WINDOW_DEFAULT_WIDTH,
    WINDOW_MIN_HEIGHT,
    WINDOW_MIN_WIDTH,
)
from .i18n.translator import Translator
from ..ports.events import EventBus
from .event_pump import EventPump
from .router import NAV_KEY_TO_INDEX
from .shell import LANG_SUFFIX, THEME_DEFAULTS, THEME_KEYS, ShellBody
from .theme.qss import default_template_path, render_qss
from .theme.tokens import (
    ThemeMode,
    ThemeTokens,
    normalize_font_scale,
    palette_for,
    scaled_tokens,
    tokens_for,
)
from .views.base import PageBase

logger = logging.getLogger(__name__)


def default_ui_settings() -> QSettings:
    """``%APPDATA%\\BucketSync\\Publisher.ini`` (INI, not the registry)."""
    return QSettings(
        QSettings.Format.IniFormat, QSettings.Scope.UserScope, QT_SETTINGS_ORG, QT_SETTINGS_APP
    )


class MainWindow(QMainWindow):
    """The application window: shell + status bar + theme/i18n wiring."""

    themeChanged = Signal(str)
    fontScaleChanged = Signal(str)

    def __init__(
        self,
        bus: EventBus,
        translator: Translator,
        pump: EventPump,
        settings: object | None = None,
        *,
        theme: ThemeMode | str | None = None,
        template_path: Path | str | None = None,
        views: tuple[PageBase, ...] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._bus = bus
        self._translator = translator
        self._pump = pump
        # Duck-typed value/setValue: QSettings in tests, TomlUiSettings in the
        # composition root (ADR-019 keeps infrastructure out of ui/).
        self._settings = settings if settings is not None else default_ui_settings()
        self._persist_preference: Callable[[str, object], None] | None = None
        self._template_path = (
            Path(template_path) if template_path is not None else default_template_path()
        )
        self._theme_mode = ThemeMode.SYSTEM
        self._tokens: ThemeTokens = tokens_for(ThemeMode.SYSTEM)
        self._event_count = 0
        self._last_event: object | None = None
        self._font_scale = normalize_font_scale(
            self._settings.value(SETTINGS_KEY_FONT_SCALE)
        )

        self.setMinimumSize(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
        self.resize(WINDOW_DEFAULT_WIDTH, WINDOW_DEFAULT_HEIGHT)
        self.setObjectName("mainWindow")

        self.shell = ShellBody(translator, views)
        self.setCentralWidget(self.shell)
        # Convenience accessors (also used by tests and the capture script).
        self.chrome = self.shell.chrome
        self.rail = self.shell.rail
        self.router = self.shell.router
        self.margin = self.shell.margin

        self._build_status_bar()
        self._connect_signals()
        self._install_shortcuts()

        mode: ThemeMode | str = theme if theme is not None else ThemeMode.parse(
            self._settings.value(SETTINGS_KEY_THEME)
        )
        self.set_theme(mode, persist=False)
        self._retranslate()
        self.shell.apply_breakpoint(self.width())
        self._pump.start()

    # -- construction helpers ---------------------------------------------
    def set_preference_writer(self, writer: Callable[[str, object], None] | None) -> None:
        """Let the composition root defer ``ui.toml`` writes off T-main.

        Tests keep the synchronous ``QSettings`` path; the app injects
        ``TaskRunner.submit`` so a slow AV/file write cannot freeze the window
        while the user switches theme/language.
        """
        self._persist_preference = writer

    def _persist(self, key: str, value: object) -> None:
        if self._persist_preference is not None:
            self._persist_preference(key, value)
        else:
            self._settings.setValue(key, value)

    def _build_status_bar(self) -> None:
        bar = QStatusBar(self)
        bar.setObjectName("statusBar")
        bar.setSizeGripEnabled(False)
        bar.setFixedHeight(STATUS_HEIGHT)
        self.setStatusBar(bar)

        self._status_hint = QLabel(bar)
        self._status_hint.setObjectName("statusHint")
        bar.addWidget(self._status_hint, 1)

        self._status_labels: dict[str, QLabel] = {}
        for key, accent in (("version", False), ("theme", False), ("lang", False), ("events", True)):
            label = QLabel(bar)
            label.setObjectName("statusItem")
            if accent:
                label.setProperty("accent", True)
            bar.addPermanentWidget(label)
            self._status_labels[key] = label

    def _connect_signals(self) -> None:
        self.chrome.themeSelected.connect(self._on_theme_selected)
        self.chrome.languageSelected.connect(self._on_language_selected)
        self.chrome.bucketChipClicked.connect(lambda: self.router.navigate("settings"))
        self._pump.eventReceived.connect(self._on_event)
        self._translator.languageChanged.connect(self._on_language_changed)
        hints = QGuiApplication.styleHints() if QGuiApplication.instance() else None
        if hints is not None and hasattr(hints, "colorSchemeChanged"):
            hints.colorSchemeChanged.connect(self._on_color_scheme_changed)

    def _install_shortcuts(self) -> None:
        self._shortcuts: list[QShortcut] = []
        for index in NAV_KEY_TO_INDEX.values():
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(lambda page=index: self.router.set_current_index(page))
            self._shortcuts.append(shortcut)

    # -- theme -------------------------------------------------------------
    def set_theme(self, mode: ThemeMode | str, *, persist: bool = True) -> None:
        """Apply a theme (SYSTEM is resolved through ``QStyleHints.colorScheme``)."""
        parsed = ThemeMode.parse(mode)
        tokens = scaled_tokens(tokens_for(parsed), self._font_scale)
        app = QApplication.instance()
        if app is not None:
            try:
                app.setStyleSheet(render_qss(tokens, self._template_path))
            except OSError:
                logger.exception("could not render the stylesheet from %s", self._template_path)
            app.setPalette(palette_for(tokens))
        self._theme_mode = parsed
        self._tokens = tokens
        self.chrome.set_theme_checked(parsed)
        self.shell.set_tokens(tokens)
        if persist:
            self._persist(SETTINGS_KEY_THEME, parsed.value)
        self.themeChanged.emit(parsed.value)
        self._update_status()

    def font_scale(self) -> str:
        return self._font_scale

    def set_font_scale(self, scale: str, *, persist: bool = True) -> None:
        """Apply a prototype type-scale preset by re-rendering the QSS tokens."""
        normalized = normalize_font_scale(scale)
        self._font_scale = normalized
        self.set_theme(self._theme_mode, persist=False)
        if persist:
            self._persist(SETTINGS_KEY_FONT_SCALE, normalized)
        self.fontScaleChanged.emit(normalized)

    def theme_mode(self) -> ThemeMode:
        return self._theme_mode

    def tokens(self) -> ThemeTokens:
        return self._tokens

    # -- language ----------------------------------------------------------
    def set_language(self, language: str, *, persist: bool = True) -> None:
        """Hot-swap the UI language without rebuilding any widget."""
        before = self._translator.language()
        self._translator.set_language(str(language))
        if persist:
            self._persist(SETTINGS_KEY_LANGUAGE, self._translator.language())
        if self._translator.language() == before:
            self._on_language_changed(before)

    def _on_language_changed(self, locale: str) -> None:
        self.chrome.set_language_checked(locale)
        self._retranslate()

    def _retranslate(self) -> None:
        self.setWindowTitle(self._translator.tr("app.title", "Bucket Sync Publisher"))
        self.shell.retranslate(self._translator)
        self._update_status()

    # -- status bar --------------------------------------------------------
    def _update_status(self) -> None:
        tr = self._translator
        self._status_hint.setText(tr.tr("status.m0", "M1 · LOCAL WORKSPACE"))
        self._status_labels["version"].setText(
            f"{tr.tr('status.version', 'VERSION')} {VERSION_LABEL}"
        )
        theme_key = THEME_KEYS[self._theme_mode]
        self._status_labels["theme"].setText(
            f"{tr.tr('status.theme', 'THEME')} {tr.tr(theme_key, THEME_DEFAULTS[self._theme_mode])}"
        )
        suffix = LANG_SUFFIX.get(tr.language(), "en")
        self._status_labels["lang"].setText(
            f"{tr.tr('status.lang', 'LANG')} {tr.tr(f'lang.menu.{suffix}', tr.language())}"
        )
        self._status_labels["events"].setText(
            f"{tr.tr('status.events', 'EVENTS')} {self._event_count}"
        )

    @property
    def event_count(self) -> int:
        return self._event_count

    @property
    def last_event(self) -> object | None:
        return self._last_event

    @property
    def translator(self) -> Translator:
        return self._translator

    @property
    def bus(self) -> EventBus:
        return self._bus

    @property
    def pump(self) -> EventPump:
        return self._pump

    def _on_event(self, event: object) -> None:
        self._event_count += 1
        self._last_event = event
        self._status_labels["events"].setText(
            f"{self._translator.tr('status.events', 'EVENTS')} {self._event_count}"
        )

    # -- handlers ----------------------------------------------------------
    def _on_theme_selected(self, mode: str) -> None:
        self.set_theme(ThemeMode.parse(mode), persist=True)

    def _on_language_selected(self, code: str) -> None:
        self.set_language(code, persist=True)

    def _on_color_scheme_changed(self, _scheme: object = None) -> None:
        if self._theme_mode is ThemeMode.SYSTEM:
            self.set_theme(ThemeMode.SYSTEM, persist=False)

    # -- Qt overrides ------------------------------------------------------
    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self.shell.apply_breakpoint(event.size().width())

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt override
        modifiers = event.modifiers()
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            index = NAV_KEY_TO_INDEX.get(event.key())
            if index is not None:
                self.router.set_current_index(index)
                event.accept()
                return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt override
        """Stop the pump before the window goes away (no orphan timer)."""
        self._pump.stop()
        super().closeEvent(event)
