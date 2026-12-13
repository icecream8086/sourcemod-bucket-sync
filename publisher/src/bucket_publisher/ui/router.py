"""Page stack + navigation.

``Ctrl+1..5`` lives in two places on purpose: a real ``QShortcut`` (the normal
path) and a ``MainWindow.keyPressEvent`` fallback for platforms/tests where the
shortcut map is not active. Only one of the two ever sees a given key event.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QSizePolicy, QStackedWidget, QWidget

from .i18n.translator import Translator
from .views.base import PageBase

NAV_KEY_TO_INDEX = {
    Qt.Key.Key_1: 0,
    Qt.Key.Key_2: 1,
    Qt.Key.Key_3: 2,
    Qt.Key.Key_4: 3,
    Qt.Key.Key_5: 4,
}


class Router(QStackedWidget):
    """Holds the five pages; emits ``pageChanged`` for the rail to follow."""

    pageChanged = Signal(int)

    def __init__(self, views: tuple[PageBase, ...] | list[PageBase], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pages")
        # Ignored/Ignored: the stack must not size itself from its widest page.
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.setMinimumSize(0, 0)
        self._views: list[PageBase] = list(views)
        for view in self._views:
            self.addWidget(view)
        self.currentChanged.connect(self.pageChanged.emit)

    # -- API ---------------------------------------------------------------
    def set_current_index(self, index: int) -> None:
        if 0 <= index < self.count() and index != self.currentIndex():
            self.setCurrentIndex(index)

    def navigate(self, page: int | str) -> bool:
        """Navigate by index or ``page_id``; returns False when unknown."""
        if isinstance(page, int):
            if 0 <= page < self.count():
                self.set_current_index(page)
                return True
            return False
        for index, view in enumerate(self._views):
            if view.page_id == page:
                self.set_current_index(index)
                return True
        return False

    def page_ids(self) -> tuple[str, ...]:
        return tuple(view.page_id for view in self._views)

    def views(self) -> tuple[PageBase, ...]:
        return tuple(self._views)

    def current_page_id(self) -> str:
        index = self.currentIndex()
        if 0 <= index < len(self._views):
            return self._views[index].page_id
        return ""

    def retranslate(self, translator: Translator) -> None:
        for view in self._views:
            view.retranslate(translator)
