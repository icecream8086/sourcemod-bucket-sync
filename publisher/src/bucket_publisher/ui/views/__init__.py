"""The five M0 pages, registered in rail order."""

from __future__ import annotations

from .base import PageBase
from .entries import EntriesView
from .overview import OverviewView
from .settings import SettingsView
from .sources import SourcesView
from .upload import UploadView

VIEW_CLASSES: tuple[type[PageBase], ...] = (
    OverviewView,
    EntriesView,
    UploadView,
    SourcesView,
    SettingsView,
)


def create_views(translator) -> tuple[PageBase, ...]:
    """Instantiate the pages once, in rail order."""
    return tuple(cls(translator) for cls in VIEW_CLASSES)


__all__ = [
    "VIEW_CLASSES",
    "EntriesView",
    "OverviewView",
    "PageBase",
    "SettingsView",
    "SourcesView",
    "UploadView",
    "create_views",
]
