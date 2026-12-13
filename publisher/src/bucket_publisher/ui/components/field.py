"""Shared "field sheet" widgets used by the data pages.

These are pure presentation: no service calls, no state beyond what the caller
sets. QSS lives in ``resources/style.qss.tmpl`` (object names / dynamic
properties) so every page speaks the same visual language.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..i18n.translator import Translator


def repolish(widget: QWidget) -> None:
    """Re-evaluate QSS for ``widget`` and its children.

    Qt does not re-evaluate descendant selectors (e.g.
    ``QFrame#statTile[tone="lime"] QLabel#statValue``) when a *parent* property
    changes, so every child must be unpolished/polished too.
    """

    targets = [widget, *widget.findChildren(QWidget)]
    for target in targets:
        style = target.style()
        if style is not None:
            style.unpolish(target)
            style.polish(target)
        target.update()


class StatTile(QFrame):
    """A small instrument tile: kicker, big value, meta line."""

    def __init__(
        self,
        translator: Translator,
        *,
        tone: str = "plain",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("statTile")
        self.setProperty("tone", tone)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(96)
        self._translator = translator

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(3)

        self.kicker = QLabel(self)
        self.kicker.setObjectName("statKicker")
        self.value = QLabel(self)
        self.value.setObjectName("statValue")
        self.meta = QLabel(self)
        self.meta.setObjectName("statMeta")
        self.meta.setWordWrap(True)

        layout.addWidget(self.kicker)
        layout.addWidget(self.value)
        layout.addWidget(self.meta)

    def set_data(self, kicker: str, value: str, meta: str = "") -> None:
        self.kicker.setText(kicker)
        self.value.setText(value)
        self.meta.setText(meta)
        self.meta.setVisible(bool(meta))

    def set_tone(self, tone: str) -> None:
        self.setProperty("tone", tone)
        repolish(self)


class StatusPill(QLabel):
    """A compact status chip; ``state`` is a domain status or job state."""

    def __init__(self, text: str = "", *, state: str = "draft", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setObjectName("statusPill")
        self.setProperty("state", state)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)

    def set_state(self, state: str, text: str | None = None) -> None:
        self.setProperty("state", state)
        if text is not None:
            self.setText(text)
        repolish(self)


class Banner(QFrame):
    """Inline warning/error strip (conflict, credentials, blocked plan)."""

    def __init__(
        self,
        translator: Translator,
        *,
        tone: str = "warning",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("banner")
        self.setProperty("tone", tone)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._translator = translator

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(10)
        self.text_label = QLabel(self)
        self.text_label.setObjectName("bannerText")
        self.text_label.setWordWrap(True)
        row.addWidget(self.text_label, 1)

    def set_text(self, text: str) -> None:
        self.text_label.setText(text)
        self.setVisible(bool(text))

    def set_tone(self, tone: str) -> None:
        self.setProperty("tone", tone)
        repolish(self)


class SectionHead(QWidget):
    """Kicker + title + optional action row, used above cards/tables."""

    def __init__(
        self,
        translator: Translator,
        kicker: str = "",
        title: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("sectionHead")
        self._translator = translator

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        texts = QVBoxLayout()
        texts.setSpacing(1)
        self.kicker_label = QLabel(self)
        self.kicker_label.setObjectName("sectionKicker")
        self.title_label = QLabel(self)
        self.title_label.setObjectName("sectionTitle")
        texts.addWidget(self.kicker_label)
        texts.addWidget(self.title_label)
        row.addLayout(texts, 1)
        self.action_row = QHBoxLayout()
        self.action_row.setSpacing(6)
        row.addLayout(self.action_row, 0)

        self.set(kicker, title)

    def set(self, kicker: str, title: str) -> None:
        self.kicker_label.setText(kicker)
        self.kicker_label.setVisible(bool(kicker))
        self.title_label.setText(title)
        self.title_label.setVisible(bool(title))

    def add_action(self, widget: QWidget) -> None:
        self.action_row.addWidget(widget)


__all__ = ["Banner", "SectionHead", "StatTile", "StatusPill", "repolish"]
