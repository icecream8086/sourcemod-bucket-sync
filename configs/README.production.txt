bucket-sync production package
==============================

Layout:
  addons/sourcemod/extensions/bucket_sync.ext.2.l4d2.so
  addons/sourcemod/extensions/libopendal_c.so
  addons/sourcemod/plugins/bucket_sync.smx
  addons/sourcemod/configs/bucket_sync.toml   (production config)
  addons/sync_map.toml                        (production map)

Before starting srcds, set:
  BUCKET_ACCESS_KEY
  BUCKET_SECRET_KEY
  STEAM_API_KEY            (optional if the SWD degraded path is enough)

The config uses:
  details_api = "publishedfileservice"
  degraded_fallback = "steamworkshopdownloader"
  extract_into_subdir = false

So Steam details first use the official API/proxy; if that fails, the
third-party steamworkshopdownloader details provider is used for resolution
only. Downloads still go directly to the returned CDN file_url.

The package does NOT delete files. `sync clean` only removes sidecars/staging;
`sync prune` only removes manifest-recorded files and refuses shared
addons/cfg targets without a managed archive manifest.

Console: sync | sync force | sync cancel | sync help
(sm_sync for admins with the cfg flag)
