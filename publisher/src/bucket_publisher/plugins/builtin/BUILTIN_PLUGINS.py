"""Static registry of built-in plugins (PLUGIN-CONTRACT section 4).

One tuple, explicit imports, no directory scanning — a PyInstaller onefile build
has no ``plugins/builtin/`` directory at runtime, only ``FrozenImporter``, so
discovery by filesystem would silently find nothing in the shipped executable.

Each entry pairs a code-level :class:`PluginManifest` (built-ins have no
``plugin.toml`` and no ``plugin.sha256``; they are frozen with the exe) with the
importable module that holds the ``Plugin`` object. The loader imports
``module`` and takes ``entry_attr`` from it exactly like an on-disk plugin, so
the code path is identical.

M3 ships the host only: the three reference plugins from PLUGIN-CONTRACT
section 14 (``s3-storage``, ``local-files-source``, ``toml-exporter``) are added
by their own milestone. Keeping the tuple empty is a valid state — the loader
must start with nothing built in, and the contract test that compares this
tuple with PyInstaller ``hiddenimports`` then asserts both are empty.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...plugin_api import PluginManifest


@dataclass(frozen=True, slots=True)
class BuiltinPluginSpec:
    """One built-in plugin: a code-level manifest plus its importable module."""

    manifest: PluginManifest
    module: str
    entry_attr: str = "plugin"

    @property
    def plugin_id(self) -> str:
        return self.manifest.id


BUILTIN_PLUGINS: tuple[BuiltinPluginSpec, ...] = ()

__all__ = ["BUILTIN_PLUGINS", "BuiltinPluginSpec"]
