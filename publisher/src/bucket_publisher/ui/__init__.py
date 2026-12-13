"""UI layer: the only package allowed to import PySide6 widgets.

Subpackages: ``views`` (passive pages), ``theme`` (tokens + QSS), ``i18n``
(Translator), plus the shell widgets and the event pump. UI code never imports a
storage/adapter module or a backend SDK; those arrive only by injection from
``app.py``.
"""

from __future__ import annotations
