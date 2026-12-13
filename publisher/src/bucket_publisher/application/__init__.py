"""Application layer: use cases, transaction boundaries and orchestration.

Everything here is Qt-free and adapter-free: services receive the frozen
protocols from :mod:`bucket_publisher.ports` (``CatalogStore``,
``ConfigStore``, ``EventBus``, ``Clock``, ``SyncMapGateway``) plus the pure
domain rules, and never import ``infrastructure``, ``ui`` or ``plugins``
(ARCHITECTURE section 3).

Module map:

* :mod:`~bucket_publisher.application.catalog_service` -- bucket profiles,
  active profile, entry stats;
* :mod:`~bucket_publisher.application.entry_service` -- entry CRUD, ``sync``
  toggle, ``probe_file``/``attach_local_file``, workspace clear;
* :mod:`~bucket_publisher.application.import_service` -- ``sync_map.toml``
  import (all-or-nothing on syntax errors);
* :mod:`~bucket_publisher.application.export_service` -- §4.6 export gate,
  atomic write, ``needs_reexport`` reset;
* :mod:`~bucket_publisher.application.sync_map_codec` -- the only place that
  knows the textual shape of ``sync_map.toml``;
* :mod:`~bucket_publisher.application.jobs` -- job identity/registry;
* ``publish_service``/``upload_engine``/``probe_service``/``connectivity`` --
  M2 upload orchestration and the connection probe.

Importing this package has no side effects: submodules are imported explicitly
so tests and the composition root stay in control of adapter construction.
"""

from __future__ import annotations

__all__: tuple[str, ...] = ()
