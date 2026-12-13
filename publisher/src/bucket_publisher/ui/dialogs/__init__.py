"""Modal editors owned by the Entries / Sources pages.

Every dialog takes ``(translator, controller, ... , parent=None)``, is
constructible with ``controller=None`` for pure-render tests, talks to the
application layer only through controller signals, and swaps text in
``retranslate`` without rebuilding widgets.
"""

from __future__ import annotations

from .entry_dialog import EntryDialog
from .import_dialog import ImportDialog
from .profile_dialog import ProfileDialog

__all__ = ["EntryDialog", "ImportDialog", "ProfileDialog"]
