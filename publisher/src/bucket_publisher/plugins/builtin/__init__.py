"""Built-in plugin packages, statically registered in ``BUILTIN_PLUGINS``.

``pkgutil.iter_modules``/``Path.glob`` are unusable here: a PyInstaller onefile
build only has ``FrozenImporter``, so the source directory does not exist at
runtime (PLUGIN-CONTRACT section 12). The tuple in
:mod:`bucket_publisher.plugins.builtin.BUILTIN_PLUGINS` is the only registry.
"""

from __future__ import annotations

__all__: list[str] = []
