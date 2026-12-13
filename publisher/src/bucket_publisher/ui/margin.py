"""Right margin: the survey plate plus cache / notes / workspace blocks.

Hidden entirely below 1400px window width (``ShellBody.apply_breakpoint``);
the prototype moves it under the sheet, M0 simply drops it.

The margin is read-only: the map points at the active bucket region
(``set_bucket``), while ``set_workspace`` and ``set_cache_state`` accept the
exact strings the composition root wants to show. Nothing here derives or
invents cache values - with no injection the cache block shows its "none" copy
and the workspace block stays hidden.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..constants import MARGIN_WIDTH
from .i18n.translator import Translator
from .theme.qss import font_mapping
from .theme.tokens import ThemeTokens, tokens_for
from .widgets.world_map import WorldMapPlate

#: Stamp defaults for new margin keys (localized once the packs carry them).
KEY_MAP_DEFAULT = "KEY MAP"
CATALOG_STAMP_DEFAULT = "CATALOG"
#: Long workspace paths are elided to the block's text width (mono 11px) so a
#: path can never widen the fixed 300px margin.
WORKSPACE_TEXT_WIDTH = 226


def _elide_middle(text: str, width: int = WORKSPACE_TEXT_WIDTH) -> str:
    """Middle-elide ``text`` in the margin's mono font (full text stays in the tooltip)."""
    font = QFont(font_mapping()["font_mono"])
    font.setPixelSize(tokens_for("default").fs_micro)
    return QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideMiddle, width)


def _localized(translator: Translator, key: str, default: str) -> str:
    """Locale text when the pack knows ``key``, else the field-ops stamp."""
    if key in translator.keys():
        return translator.tr(key, default)
    return default


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


class _MarginBlock(QFrame):
    """A titled margin block: mono kicker / title / right stamp, rule, body."""

    def __init__(
        self, *, kind: str = "", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("marginBlock")
        self.setProperty("kind", kind)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(14, 12, 14, 14)
        self.column.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.kicker = QLabel(self)
        self.kicker.setObjectName("marginBlockKicker")
        self.kicker.hide()
        self.title = QLabel(self)
        self.title.setObjectName("marginBlockTitle")
        self.stamp = QLabel(self)
        self.stamp.setObjectName("marginBlockStamp")
        self.stamp.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        header.addWidget(self.kicker, 0)
        header.addWidget(self.title, 1)
        header.addWidget(self.stamp, 0)

        self.rule = QFrame(self)
        self.rule.setObjectName("marginBlockRule")
        self.rule.setFixedHeight(1)

        self.body = QLabel(self)
        self.body.setObjectName("marginBlockBody")
        self.body.setWordWrap(True)
        self.body.setMinimumWidth(0)
        # A long unbreakable path must never widen the fixed 300px margin.
        self.body.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )

        self.column.addLayout(header)
        self.column.addWidget(self.rule)
        self.column.addWidget(self.body)

    def add_widget(self, widget: QWidget, *, before_body: bool = False) -> None:
        """Append a widget; ``before_body`` keeps the body as the caption."""
        if before_body:
            self.column.insertWidget(self.column.indexOf(self.body), widget)
        else:
            self.column.addWidget(widget)


class MarginPanel(QScrollArea):
    """Fixed 300px column: kicker, plate, workspace, cache and notes."""

    def __init__(self, translator: Translator, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("margin")
        self.setFixedWidth(MARGIN_WIDTH)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumHeight(0)
        self._translator = translator
        self._workspace: str | None = None
        self._cache_state: str | None = None
        self._region: str | None = None

        content = QWidget()
        content.setObjectName("marginContent")
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        content.setMinimumSize(0, 0)

        column = QVBoxLayout(content)
        column.setContentsMargins(16, 22, 16, 18)
        column.setSpacing(14)

        self.kicker = QLabel(content)
        self.kicker.setObjectName("marginKicker")
        self.kicker.setWordWrap(True)

        self.kicker_rule = QFrame(content)
        self.kicker_rule.setObjectName("marginRule")
        self.kicker_rule.setFixedHeight(1)

        # -- plate: head (PLATE 01 + KEY MAP), map, caption ----------------
        self._plate_block = _MarginBlock(kind="plate", parent=content)
        self.plate = WorldMapPlate(translator, content)
        self.plate.set_bucket(None)  # M0: no profile -> map without marker
        self._plate_block.add_widget(self.plate, before_body=True)
        self.plate_caption = self._plate_block.body
        self.plate_caption.setObjectName("marginPlateCaption")

        # -- workspace: hidden until the lead injects a path ---------------
        self._workspace_block = _MarginBlock(kind="workspace", parent=content)
        self._workspace_block.body.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self._workspace_block.hide()

        # -- cache / notes -------------------------------------------------
        self._cache_block = _MarginBlock(kind="cache", parent=content)
        self._notes_block = _MarginBlock(kind="notes", parent=content)

        column.addWidget(self.kicker)
        column.addWidget(self.kicker_rule)
        column.addWidget(self._plate_block)
        column.addWidget(self._workspace_block)
        column.addWidget(self._cache_block)
        column.addWidget(self._notes_block)
        column.addStretch(1)

        self.setWidget(content)
        self.retranslate(translator)

    # -- injection ---------------------------------------------------------
    def set_tokens(self, tokens: ThemeTokens) -> None:
        self.plate.set_tokens(tokens)

    def set_bucket(self, region: str | None) -> None:
        """Point the map at the active bucket region (``None`` = no marker)."""
        self._region = region
        self.plate.set_bucket(region)

    def set_workspace(self, path: str | None) -> None:
        """Show the read-only workspace path; ``None`` hides the block again."""
        clean = (path or "").strip() or None
        self._workspace = clean
        if clean is None:
            self._workspace_block.body.clear()
            self._workspace_block.body.setToolTip("")
            self._workspace_block.hide()
            return
        self._workspace_block.body.setText(_elide_middle(clean))
        self._workspace_block.body.setToolTip(clean)
        self._workspace_block.show()

    def set_cache_state(self, text: str | None) -> None:
        """Show the injected catalog-cache readout; ``None`` restores "none"."""
        self._cache_state = (text or "").strip() or None
        self._render_cache()

    @property
    def workspace_path(self) -> str | None:
        return self._workspace

    @property
    def cache_state(self) -> str | None:
        return self._cache_state

    # -- rendering ---------------------------------------------------------
    def _render_cache(self) -> None:
        injected = self._cache_state is not None
        self._cache_block.body.setText(
            self._cache_state
            or self._translator.tr("margin.cache.empty", "- none -")
        )
        self._cache_block.body.setProperty("injected", injected)
        _repolish(self._cache_block.body)

    def retranslate(self, translator: Translator) -> None:
        self._translator = translator
        self.kicker.setText(translator.tr("margin.kicker", "PLATE / CACHE / JOB NOTES"))
        self._plate_block.title.setText(translator.tr("margin.plate", "PLATE 01"))
        self._plate_block.stamp.setText(
            _localized(translator, "margin.keymap", KEY_MAP_DEFAULT)
        )
        self.plate_caption.setText(
            translator.tr("margin.plate.caption", "BUCKET LOCATION - WORLD MAP")
        )
        self.plate.retranslate(translator)

        self._workspace_block.title.setText(
            translator.tr("settings.workspace.title", "WORKSPACE")
        )
        self._workspace_block.stamp.setText(
            translator.tr("settings.workspace.meta", "LOCAL ONLY")
        )

        self._cache_block.title.setText(translator.tr("margin.cache", "CACHE"))
        self._cache_block.stamp.setText(CATALOG_STAMP_DEFAULT)
        self._render_cache()

        self._notes_block.title.setText(translator.tr("margin.notes", "NOTES"))
        self._notes_block.body.setText(
            translator.tr(
                "margin.notes.empty", "M0 skeleton: no workspace attached."
            )
        )
        self.setAccessibleName(translator.tr("margin.aria", "Plate, cache and job notes"))
