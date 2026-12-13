"""Fixture: absolute sibling import — must fail; ``sys.path`` is never modified."""

import helpers  # noqa: F401  (deliberately unsupported, see PLUGIN-CONTRACT section 4)

from bucket_publisher.plugin_api import PluginManifest  # noqa: F401


class Plugin:
    def activate(self, ctx) -> None:
        raise AssertionError("never reached")


plugin = Plugin()
