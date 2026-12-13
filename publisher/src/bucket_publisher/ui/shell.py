"""Shell: chrome bar, three-column body and the 1400px breakpoint.

    ChromeBar (64px)
    +--------+--------------------------+--------+
    | rail   | router (QStackedWidget)  | margin |
    +--------+--------------------------+--------+

Below 1400px the margin is hidden (the rail keeps its 244px width; collapsing it
is a later milestone).

The chrome follows the prototype's field-ops stamp: a bordered brand mark tile,
the two-line wordmark (``BUCKET SYNC`` / orange ``PUBLISHER``), the bucket switch
with an *injected* link state, and a right-side meta stamp (``OP / FIELD-01``)
in front of the theme and language menus. Nothing here invents connectivity: the
bucket state is only what the composition root injects through
``set_bucket_status``.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QFont, QFontMetrics
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..constants import CHROME_HEIGHT, MARGIN_BREAKPOINT
from .i18n.translator import Translator
from .theme.qss import font_mapping
from .theme.tokens import ThemeMode, ThemeTokens, tokens_for
from .margin import MarginPanel
from .rail import RailNav
from .router import Router
from .views.base import PageBase
from .views import create_views

THEME_KEYS = {mode: f"theme.{mode.value.replace('-', '_')}" for mode in ThemeMode}
THEME_DEFAULTS = {
    ThemeMode.SYSTEM: "SYSTEM",
    ThemeMode.DEFAULT: "DEFAULT",
    ThemeMode.DARK: "DARK",
    ThemeMode.EYE_CARE: "EYE-CARE",
}
LANG_SUFFIX = {"zh-CN": "zh", "en-US": "en"}

#: Defaults for the shell stamps. New locale keys may land in the packs later;
#: until they do the field-ops English stamp is used (see ``_localized``).
BUCKET_LABEL_DEFAULT = "BUCKET"
OP_STAMP_DEFAULT = "OP / FIELD-01"
#: Long profile names are middle-elided inside the chip (full name in tooltip).
BUCKET_TEXT_WIDTH = 220


def _elide_middle(text: str, width: int = BUCKET_TEXT_WIDTH) -> str:
    """Middle-elide ``text`` in the chip's mono font (keeps the tail readable)."""
    font = QFont(font_mapping()["font_mono"])
    font.setPixelSize(tokens_for("default").fs_micro)
    return QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideMiddle, width)


def _localized(translator: Translator, key: str, default: str) -> str:
    """Locale text when the current pack knows ``key``, else the fixed stamp.

    Shell stamps are additive copy: the lead may add them to ``locales/*.json``
    after this pass. Calling ``tr`` for an unknown key would record it in
    ``Translator.missing_keys()`` (CI asserts that set is empty), so an unknown
    key deliberately falls back to its English field-ops default.
    """
    if key in translator.keys():
        return translator.tr(key, default)
    return default


def _repolish(widget: QWidget) -> None:
    """Re-evaluate QSS dynamic-property descendants (Qt does not do it itself)."""
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


class BucketChip(QFrame):
    """``BUCKET · <name>`` chip with an injected link-state readout.

    The status text is never inferred: the composition root injects exactly the
    string the rest of the app knows (``未探测`` / ``READY`` ...) through
    :meth:`set_status`; without it the LED and label stay hidden instead of
    showing a fake "connected" state. ``clicked`` opens the settings page,
    matching the old ``QToolButton`` behaviour.
    """

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("chromeBucketChip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

        self._label_text = BUCKET_LABEL_DEFAULT
        self._bucket_name: str | None = None
        self._none_text = "NO PROFILE"
        self._status_text = ""
        self._status_tone = "unknown"

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 6, 12, 6)
        row.setSpacing(8)

        self.label = QLabel(self)
        self.label.setObjectName("chromeBucketChipLabel")
        self.value = QLabel(self)
        self.value.setObjectName("chromeBucketChipValue")
        self.value.setMinimumWidth(0)
        self.value.setMaximumWidth(260)
        self.dot = QFrame(self)
        self.dot.setObjectName("chromeBucketChipDot")
        self.dot.setFixedSize(7, 7)
        self.dot.setProperty("state", "unknown")
        self.status = QLabel(self)
        self.status.setObjectName("chromeBucketChipState")

        for child in (self.label, self.value, self.dot, self.status):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        row.addWidget(self.label)
        row.addWidget(self.value)
        row.addSpacing(2)
        row.addWidget(self.dot)
        row.addWidget(self.status)

        self.set_status(None)
        self._sync_values()

    # -- state -------------------------------------------------------------
    def set_label(self, text: str) -> None:
        """Set the localized ``BUCKET`` kicker (``·`` is appended here)."""
        self._label_text = (text or BUCKET_LABEL_DEFAULT).strip() or BUCKET_LABEL_DEFAULT
        self._sync_values()

    def set_bucket(self, name: str | None, *, none_text: str | None = None) -> None:
        """Show ``name`` in the chip; ``None`` renders the ``NO PROFILE`` copy."""
        self._bucket_name = name.strip() if name else None
        if none_text is not None:
            self._none_text = none_text
        self._sync_values()

    def set_status(self, text: str | None, *, tone: str | None = None) -> None:
        """Show the injected link state (``None`` hides LED + label)."""
        clean = (text or "").strip()
        self._status_text = clean
        self._status_tone = (tone or "unknown").strip() or "unknown"
        if not clean:
            self.status.clear()
            self.status.hide()
            self.dot.hide()
            self._sync_values()
            return
        self.status.setText(clean)
        self.status.setProperty("state", self._status_tone)
        self.dot.setProperty("state", self._status_tone)
        _repolish(self.status)
        _repolish(self.dot)
        self.status.show()
        self.dot.show()
        self._sync_values()

    @property
    def bucket_name(self) -> str | None:
        return self._bucket_name

    @property
    def status_text(self) -> str:
        return self._status_text

    @property
    def status_tone(self) -> str:
        return self._status_tone

    def text(self) -> str:
        """The readable chip text, e.g. ``BUCKET · local minio``."""
        return f"{self._label_text} · {self.value.text()}".strip()

    # -- internals ---------------------------------------------------------
    def _sync_values(self) -> None:
        self.label.setText(f"{self._label_text} ·")
        value = self._bucket_name or self._none_text
        self.value.setText(_elide_middle(value))
        self.value.setToolTip(value)
        accessible = f"{self._label_text} · {value}"
        if self._status_text:
            accessible = f"{accessible} · {self._status_text}"
        self.setAccessibleName(accessible)

    # -- interaction -------------------------------------------------------
    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.key() in (
            Qt.Key.Key_Return,
            Qt.Key.Key_Enter,
            Qt.Key.Key_Space,
        ):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class ChromeBar(QFrame):
    """Top bar: brand, bucket chip, meta stamp, theme and language menus."""

    themeSelected = Signal(str)
    languageSelected = Signal(str)
    bucketChipClicked = Signal()

    def __init__(self, translator: Translator, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("chrome")
        self.setFixedHeight(CHROME_HEIGHT)
        self._translator = translator
        self._theme_mode = ThemeMode.SYSTEM
        self._language = translator.language()
        self._bucket_name: str | None = None
        self._bucket_status: str | None = None
        self._bucket_tone: str | None = None

        row = QHBoxLayout(self)
        row.setContentsMargins(20, 0, 18, 0)
        row.setSpacing(14)

        # Brand mark tile + two-line wordmark.
        self.mark = QFrame(self)
        self.mark.setObjectName("chromeMark")
        self.mark.setFixedSize(36, 36)
        mark_layout = QVBoxLayout(self.mark)
        mark_layout.setContentsMargins(0, 0, 0, 0)
        mark_layout.setSpacing(0)
        self.mark_text = QLabel("BS", self.mark)
        self.mark_text.setObjectName("chromeMarkText")
        self.mark_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mark_layout.addWidget(self.mark_text)

        brand_col = QVBoxLayout()
        brand_col.setSpacing(2)
        self.brand = QLabel(self)
        self.brand.setObjectName("chromeBrand")
        self.brand_sub = QLabel(self)
        self.brand_sub.setObjectName("chromeBrandSub")
        brand_col.addStretch(1)
        brand_col.addWidget(self.brand)
        brand_col.addSpacing(1)
        brand_col.addWidget(self.brand_sub)
        brand_col.addStretch(1)

        self._rule = QFrame(self)
        self._rule.setObjectName("chromeRule")
        self._rule.setFixedSize(1, 28)

        self.bucket_chip = BucketChip(self)
        self.bucket_chip.clicked.connect(self.bucketChipClicked.emit)

        self.op_stamp = QLabel(self)
        self.op_stamp.setObjectName("chromeOp")

        self.theme_button = QToolButton(self)
        self.theme_button.setObjectName("chromeButton")
        self.theme_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.theme_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.theme_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.theme_menu = QMenu(self.theme_button)
        self.theme_group = QActionGroup(self)
        self.theme_group.setExclusive(True)
        self._theme_actions: dict[ThemeMode, QAction] = {}
        for mode in ThemeMode:
            action = QAction(self.theme_menu)
            action.setCheckable(True)
            action.setData(mode.value)
            action.triggered.connect(
                lambda _checked=False, value=mode.value: self.themeSelected.emit(value)
            )
            self.theme_group.addAction(action)
            self.theme_menu.addAction(action)
            self._theme_actions[mode] = action
        self.theme_button.setMenu(self.theme_menu)

        self.language_button = QToolButton(self)
        self.language_button.setObjectName("chromeButton")
        self.language_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.language_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.language_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.language_menu = QMenu(self.language_button)
        self.language_group = QActionGroup(self)
        self.language_group.setExclusive(True)
        self._language_actions: dict[str, QAction] = {}
        for info in translator.available():
            action = QAction(self.language_menu)
            action.setCheckable(True)
            action.setData(info.code)
            action.triggered.connect(
                lambda _checked=False, code=info.code: self.languageSelected.emit(code)
            )
            self.language_group.addAction(action)
            self.language_menu.addAction(action)
            self._language_actions[info.code] = action
        self.language_button.setMenu(self.language_menu)

        row.addWidget(self.mark)
        row.addLayout(brand_col)
        row.addWidget(self._rule)
        row.addSpacing(2)
        row.addWidget(self.bucket_chip)
        row.addStretch(1)
        row.addWidget(self.op_stamp)
        row.addWidget(self.theme_button)
        row.addWidget(self.language_button)

        self.retranslate(translator)

    # -- state -------------------------------------------------------------
    def set_theme_checked(self, mode: ThemeMode) -> None:
        self._theme_mode = ThemeMode.parse(mode)
        action = self._theme_actions.get(self._theme_mode)
        if action is not None:
            action.setChecked(True)

    def set_language_checked(self, language: str) -> None:
        self._language = language
        action = self._language_actions.get(language)
        if action is not None:
            action.setChecked(True)

    def set_bucket(self, name: str | None) -> None:
        """Show the active bucket profile in the chrome chip (``None`` = none)."""
        self._bucket_name = name.strip() if name else None
        self.bucket_chip.set_bucket(
            self._bucket_name,
            none_text=self._translator.tr("chrome.bucket.none", "NO PROFILE"),
        )

    def set_bucket_status(self, text: str | None, *, tone: str | None = None) -> None:
        """Inject the link state (``READY`` / ``未探测`` ...); never inferred.

        ``tone`` is an optional QSS variant ``ok`` / ``warn`` / ``off`` /
        ``unknown``. The default keeps the neutral LED: the shell must not
        claim a connection the probe has not reported.
        """
        self._bucket_status = (text or "").strip() or None
        self._bucket_tone = tone
        self.bucket_chip.set_status(self._bucket_status, tone=self._bucket_tone)

    # -- i18n --------------------------------------------------------------
    def retranslate(self, translator: Translator) -> None:
        self._translator = translator
        self.brand.setText(translator.tr("chrome.brand", "BUCKET SYNC"))
        self.brand_sub.setText(translator.tr("chrome.brand.sub", "PUBLISHER"))
        hint = translator.tr("chrome.hint", "M0 - SHELL ONLY")
        self.brand.setToolTip(hint)
        self.brand_sub.setToolTip(hint)
        self.mark.setToolTip(hint)
        self.mark_text.setToolTip(hint)

        self.bucket_chip.set_label(
            _localized(translator, "chrome.bucket.label", BUCKET_LABEL_DEFAULT)
        )
        self.set_bucket(self._bucket_name)
        self.bucket_chip.setToolTip(
            translator.tr("chrome.bucket.tip", "Open settings")
        )
        self.bucket_chip.set_status(self._bucket_status, tone=self._bucket_tone)

        self.op_stamp.setText(_localized(translator, "chrome.op", OP_STAMP_DEFAULT))

        theme_label = translator.tr("chrome.theme", "THEME")
        language_label = translator.tr("chrome.language", "LANG")
        self.theme_button.setText(theme_label)
        self.language_button.setText(language_label)
        self.theme_button.setAccessibleName(theme_label)
        self.language_button.setAccessibleName(language_label)

        for mode, action in self._theme_actions.items():
            action.setText(translator.tr(THEME_KEYS[mode], THEME_DEFAULTS[mode]))
        for code, action in self._language_actions.items():
            suffix = LANG_SUFFIX.get(code, "en")
            action.setText(translator.tr(f"lang.menu.{suffix}", code))


class ShellBody(QWidget):
    """The whole shell: chrome on top, rail / pages / margin below."""

    def __init__(
        self,
        translator: Translator,
        views: tuple[PageBase, ...] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("shellBody")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setMinimumSize(0, 0)

        pages = views if views is not None else create_views(translator)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.chrome = ChromeBar(translator, self)
        root.addWidget(self.chrome)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.rail = RailNav(translator, self)
        self.router = Router(pages, self)

        self.sheet_column = QWidget(self)
        self.sheet_column.setObjectName("sheetColumn")
        self.sheet_column.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        column = QVBoxLayout(self.sheet_column)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.router, 1)

        self.margin = MarginPanel(translator, self)

        body.addWidget(self.rail)
        body.addWidget(self.sheet_column, 1)
        body.addWidget(self.margin)
        root.addLayout(body, 1)

        self.rail.navigateRequested.connect(self.router.set_current_index)
        self.router.pageChanged.connect(self._on_page_changed)
        self.router.pageChanged.connect(self._on_page_entered)

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.retranslate(translator)

    # -- layout ------------------------------------------------------------
    def apply_breakpoint(self, width: int) -> None:
        """Hide the margin below 1400px (the rail keeps its width in M0)."""
        self.margin.setHidden(width < MARGIN_BREAKPOINT)

    def _on_page_changed(self, index: int) -> None:
        self.rail.set_current_index(index, emit=False)

    def _on_page_entered(self, index: int) -> None:
        """Tell the page it became visible (controllers refresh their projection)."""
        views = self.router.views()
        if 0 <= index < len(views):
            motion = getattr(views[index], "play_enter_motion", None)
            if callable(motion):
                motion()
            hook = getattr(views[index], "on_enter", None)
            if callable(hook):
                hook()

    def set_tokens(self, tokens: ThemeTokens) -> None:
        self.margin.set_tokens(tokens)

    def retranslate(self, translator: Translator) -> None:
        self.chrome.retranslate(translator)
        self.rail.retranslate(translator)
        self.router.retranslate(translator)
        self.margin.retranslate(translator)
