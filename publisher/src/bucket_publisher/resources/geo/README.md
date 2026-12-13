# World map asset

`ne_110m_land.geojson` is the Natural Earth 1:110m land layer, downloaded from
the [natural-earth-vector](https://github.com/nvkelso/natural-earth-vector)
repository (GeoJSON export).

- Source: https://github.com/nvkelso/natural-earth-vector/blob/master/geojson/ne_110m_land.geojson
- License: public domain (Natural Earth, https://www.naturalearthdata.com/about/terms-of-use/)
- Size: ~135 KB, 110m resolution (continent outlines only, no country borders)
- Used by: `bucket_publisher.ui.widgets.world_map.WorldMapPlate`

The file is bundled into the package (`pyproject.toml` package-data) and drawn
with `QPainter`; no network access at runtime. To replace or simplify it, keep
the GeoJSON `FeatureCollection` shape (Polygon / MultiPolygon) and re-run the
UI tests and `scripts/capture_shell.py`.
