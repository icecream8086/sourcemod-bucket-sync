"""Infrastructure adapters: translate I/O into port semantics.

Only ``app.py`` (the composition root) may import this package, and this package
must not import ``application``/``ui``/``plugins``.
"""

from __future__ import annotations
