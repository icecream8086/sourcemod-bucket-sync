"""``PageBase``: the shared sheet frame for every page.

Architecture (see ``docs/VIEW-ARCHITECTURE.md``):

* ``PageBase`` owns the fixed sheet head (kicker / title / subtitle / rule) and
  the scroll container. It knows nothing about a page's content.
* A concrete page implements :meth:`build_body` and returns one widget; the base
  inserts it between the rule and the bottom stretch.
* ``retranslate`` swaps head text only; pages override it, call ``super()`` and
  then update their own body text **in place** (never rebuild widgets).

Views are composition-only: layout + ``bind_controller``. Services, SQL and
network never appear here (see ``tests/test_view_architecture.py``).
"""

from __future__ import annotations

from typing import ClassVar

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..i18n.translator import Translator
from ..motion import stagger


class PageBase(QScrollArea):
    """Scrollable sheet: fixed head + a body supplied by the concrete page."""

    page_id: ClassVar[str] = ""
    page_index: ClassVar[int] = 0
    title_key: ClassVar[str] = ""
    title_default: ClassVar[str] = ""
    subtitle_key: ClassVar[str] = ""
    subtitle_default: ClassVar[str] = ""

    def __init__(self, translator: Translator, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._translator = translator
        self.setObjectName("page")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # Never let the widest page push the window open (UI-LAYER section 8).
        self.setMinimumSize(0, 0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

        content = QWidget()
        content.setObjectName("pageContent")
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        content.setMinimumSize(0, 0)
        self._content = content

        outer = QVBoxLayout(content)
        outer.setContentsMargins(36, 26, 36, 26)
        outer.setSpacing(0)

        self.kicker = QLabel(content)
        self.kicker.setObjectName("pageKicker")
        self.title = QLabel(content)
        self.title.setObjectName("pageTitle")
        self.subtitle = QLabel(content)
        self.subtitle.setObjectName("pageSub")
        self.subtitle.setWordWrap(True)
        self.subtitle.setMinimumWidth(0)
        self._rule = QFrame(content)
        self._rule.setObjectName("pageRule")
        self._rule.setFixedHeight(1)

        outer.addWidget(self.kicker)
        outer.addSpacing(4)
        outer.addWidget(self.title)
        outer.addSpacing(2)
        outer.addWidget(self.subtitle)
        outer.addSpacing(18)
        outer.addWidget(self._rule)
        outer.addSpacing(24)
        self._body = self.build_body(content)
        outer.addWidget(self._body)
        outer.addStretch(1)

        self.setWidget(content)
        self.retranslate(translator)

    # -- contract ----------------------------------------------------------
    def build_body(self, parent: QWidget) -> QWidget:
        """Return the page body widget (implemented by every concrete page)."""
        raise NotImplementedError(f"{type(self).__name__}.build_body()")

    # -- i18n --------------------------------------------------------------
    def play_enter_motion(self) -> None:
        """The prototype's 9px "sheet rises" entrance, text/body staggered.

        Called on every navigation (and once for the startup page). Under
        ``BSP_REDUCED_MOTION=1`` this renders the final state instantly.
        """
        stagger(
            (self.kicker, self.title, self.subtitle, self._content),
            duration_ms=320,
            step_ms=45,
        )

    def retranslate(self, translator: Translator) -> None:
        """Swap sheet-head text; pages extend this for their own body."""
        self._translator = translator
        index = f"{self.page_index + 1:02d}"
        self.kicker.setText(translator.tr("page.kicker", "SHEET {index} / M1", index=index))
        self.title.setText(translator.tr(self.title_key, self.title_default))
        self.subtitle.setText(translator.tr(self.subtitle_key, self.subtitle_default))
        self.setAccessibleName(self.title.text())
        self.setAccessibleDescription(self.subtitle.text())


__all__ = ["PageBase"]
