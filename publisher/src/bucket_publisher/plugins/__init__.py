"""Host-side plugin infrastructure (loader, registry, manifest, state, breaker).

Layering (ARCHITECTURE section 3): this package may import ``ports``,
``domain``, ``plugin_api`` and the standard library. It must not import
``application``, ``ui`` or ``infrastructure`` internals; the single sanctioned
exception is the read-only path helper
:mod:`bucket_publisher.infrastructure.packaging.paths` (PLUGIN-CONTRACT
section 4 names it the one source of truth for ``exe_dir``), and even that is
imported lazily inside :func:`bucket_publisher.plugins.loader.default_plugin_root`.

``plugins/builtin/`` holds the built-in extensions; ``plugins/`` itself is the
host and is never imported by a plugin.
"""

from __future__ import annotations

__all__: list[str] = []
