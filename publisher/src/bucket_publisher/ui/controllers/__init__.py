"""Controllers: the only place a view's intent reaches an application service.

A controller lives on the GUI thread, owns no widget, imports no backend and
runs every blocking call through ``ui/tasks.py``.
"""

from __future__ import annotations

from .base import ControllerBase, UiError
from .entries_controller import EntriesController, EntryFilter
from .overview_controller import OverviewController, OverviewSnapshot
from .settings_controller import SettingsController, SettingsSnapshot
from .sources_controller import SourcesController
from .upload_controller import UploadController

__all__ = [
    "ControllerBase",
    "EntriesController",
    "EntryFilter",
    "OverviewController",
    "OverviewSnapshot",
    "SettingsController",
    "SettingsSnapshot",
    "SourcesController",
    "UiError",
    "UploadController",
]
