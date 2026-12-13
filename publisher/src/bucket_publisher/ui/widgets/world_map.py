"""World-map plate: a small equirectangular land silhouette with a bucket marker.

The map asset is Natural Earth ``ne_110m_land`` (public domain), bundled as
GeoJSON. We draw it ourselves instead of pulling in QtLocation/QGeoMap: the
plate is a static "where is the bucket" stamp, not a map widget, and a 138 KB
GeoJSON keeps the eventual onefile small.

Region coordinates are *approximate* on purpose: the marker answers "which
continent/region is this bucket in", not "which datacenter". A custom endpoint
with no known region renders the map without a marker and shows the endpoint
host in the caption.
"""

from __future__ import annotations

import json
import logging
import math
from functools import lru_cache
from pathlib import Path

from ...foundation.paths import resource_path

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from PySide6.QtGui import QPaintEvent

from ..i18n.translator import Translator
from ..theme.qss import font_mapping
from ..theme.tokens import ThemeTokens, tokens_for

logger = logging.getLogger(__name__)

# Equirectangular crop: Antarctica is dropped (it would eat the bottom third and
# carries no bucket regions). Rendering uses Web-Mercator on the Y axis: it is
# the projection people recognise from map apps and it fills a 300px rail much
# better than a flat equirectangular crop.
LON_MIN, LON_MAX = -180.0, 180.0
LAT_MIN, LAT_MAX = -58.0, 84.0


def _mercator(lat: float) -> float:
    lat = max(-85.0, min(85.0, lat))
    return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


_Y_MIN, _Y_MAX = _mercator(LAT_MIN), _mercator(LAT_MAX)
# Mercator Y is in radians, so the width/height ratio is 2*pi over the Y span
# (not 360 degrees - mixing the two units squashes the map into a strip).
ASPECT = (2 * math.pi) / (_Y_MAX - _Y_MIN)

# Approximate region centroids. Values are (latitude, longitude).
REGION_COORDS: dict[str, tuple[float, float]] = {
    "us-east-1": (38.0, -78.5),
    "us-east-2": (40.0, -83.0),
    "us-west-1": (37.8, -122.4),
    "us-west-2": (44.0, -120.5),
    "ca-central-1": (45.5, -73.6),
    "sa-east-1": (-23.5, -46.6),
    "eu-west-1": (53.3, -8.0),
    "eu-west-2": (51.5, -0.1),
    "eu-west-3": (48.9, 2.4),
    "eu-central-1": (50.1, 8.7),
    "eu-central-2": (47.4, 8.5),
    "eu-north-1": (59.3, 18.1),
    "eu-south-1": (45.5, 9.2),
    "ap-east-1": (22.3, 114.2),
    "ap-south-1": (19.1, 72.9),
    "ap-northeast-1": (35.7, 139.7),
    "ap-northeast-2": (37.6, 127.0),
    "ap-northeast-3": (34.7, 135.5),
    "ap-southeast-1": (1.35, 103.8),
    "ap-southeast-2": (-33.9, 151.2),
    "ap-southeast-3": (-6.2, 106.8),
    "me-central-1": (24.5, 54.4),
    "af-south-1": (-33.9, 18.4),
    # Cloudflare R2's "auto" has no geographic meaning; keep it marker-less.
    "auto": (0.0, 0.0),
}
_MARKERLESS = {"auto"}


def region_coords(region: str | None) -> tuple[float, float] | None:
    """Approximate (lat, lon) for an S3/R2 region, or ``None`` when unknown."""
    if not region:
        return None
    key = region.strip().lower()
    if key in _MARKERLESS:
        return None
    return REGION_COORDS.get(key)


def _resource_path() -> Path:
    return resource_path("geo", "ne_110m_land.geojson")


@lru_cache(maxsize=1)
def load_land_rings() -> tuple[tuple[tuple[float, float], ...], ...]:
    """Parse the bundled GeoJSON once; return polygon outer rings as (lon, lat)."""
    path = _resource_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.exception("world map asset unreadable: %s", path)
        return ()

    rings: list[tuple[tuple[float, float], ...]] = []
    for feature in payload.get("features", []):
        geometry = feature.get("geometry") or {}
        kind = geometry.get("type")
        coords = geometry.get("coordinates") or []
        if kind == "Polygon":
            polygons = [coords]
        elif kind == "MultiPolygon":
            polygons = coords
        else:  # pragma: no cover - the asset only contains the two kinds
            continue
        for polygon in polygons:
            if not polygon:
                continue
            ring = polygon[0]
            if not ring:
                continue
            latitudes = [float(point[1]) for point in ring]
            if max(latitudes) < LAT_MIN + 2.0:
                continue  # Antarctica
            rings.append(tuple((float(point[0]), float(point[1])) for point in ring))
    return tuple(rings)


class WorldMapPlate(QWidget):
    """Static world outline plus one marker for the active bucket region."""

    def __init__(self, translator: Translator, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tokens: ThemeTokens = tokens_for("default")
        self._translator = translator
        self._region: str | None = None
        self._rings = load_land_rings()
        self.setFixedHeight(170)
        self.setMinimumWidth(0)
        self.setAccessibleName(translator.tr("margin.plate.aria", "World map: bucket location"))
        if not self._rings:  # pragma: no cover - only when the asset is missing
            logger.warning("world map plate has no polygons; drawing a graticule only")

    # -- state -------------------------------------------------------------
    def set_tokens(self, tokens: ThemeTokens) -> None:
        self._tokens = tokens
        self.update()

    def set_bucket(self, region: str | None) -> None:
        self._region = region
        self.update()

    def bucket_region(self) -> str | None:
        return self._region

    def retranslate(self, translator: Translator) -> None:
        self._translator = translator
        self.setAccessibleName(translator.tr("margin.plate.aria", "World map: bucket location"))
        self.update()

    # -- painting ----------------------------------------------------------
    def _project(self, lon: float, lat: float, rect: QRectF) -> QPointF:
        lon = max(LON_MIN, min(LON_MAX, lon))
        lat = max(LAT_MIN, min(LAT_MAX, lat))
        x = rect.left() + (lon - LON_MIN) / (LON_MAX - LON_MIN) * rect.width()
        y = rect.top() + (_Y_MAX - _mercator(lat)) / (_Y_MAX - _Y_MIN) * rect.height()
        return QPointF(x, y)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt override
        del event
        tokens = self._tokens
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor(tokens.paper_sunk))

        border = QRectF(self.rect()).adjusted(1, 1, -2, -2)
        painter.setPen(QPen(QColor(tokens.rule_strong), 1))
        painter.drawRect(border)

        inner = border.adjusted(8, 8, -8, -16)
        map_w = inner.width()
        map_h = map_w / ASPECT
        if map_h > inner.height():
            map_h = inner.height()
            map_w = map_h * ASPECT
        map_rect = QRectF(
            inner.center().x() - map_w / 2,
            inner.center().y() - map_h / 2,
            map_w,
            map_h,
        )

        # Graticule: 60-degree meridian spacing, 30-degree parallels.
        painter.setPen(QPen(QColor(tokens.rule), 1, Qt.PenStyle.DotLine))
        for lon in (-120, -60, 0, 60, 120):
            start = self._project(lon, LAT_MIN, map_rect)
            end = self._project(lon, LAT_MAX, map_rect)
            painter.drawLine(start, end)
        for lat in (-30, 0, 30, 60):
            start = self._project(LON_MIN, lat, map_rect)
            end = self._project(LON_MAX, lat, map_rect)
            painter.drawLine(start, end)

        # Land silhouette. A tinted ink fill (instead of a paper token) keeps
        # the continents visible in all four themes without another token.
        land = QColor(tokens.ink)
        # Dark ink over light paper needs more alpha to read as a land mass;
        # light ink over dark paper already has enough contrast.
        land.setAlpha(26 if tokens.key == "dark" else 44)
        coastline = QColor(tokens.ink)
        coastline.setAlpha(130)
        painter.setPen(QPen(coastline, 1))
        painter.setBrush(land)
        for ring in self._rings:
            path = QPainterPath()
            first = True
            for lon, lat in ring:
                point = self._project(lon, lat, map_rect)
                if first:
                    path.moveTo(point)
                    first = False
                else:
                    path.lineTo(point)
            path.closeSubpath()
            painter.drawPath(path)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        coords = region_coords(self._region)
        if coords is not None:
            lat, lon = coords
            point = self._project(lon, lat, map_rect)
            colour = QColor(tokens.signal)
            halo = QColor(tokens.signal)
            halo.setAlpha(55)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(point, 11, 11)
            painter.setBrush(colour)
            painter.setPen(QPen(QColor(tokens.paper_raised), 1))
            painter.drawEllipse(point, 4, 4)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            self._draw_marker_label(painter, tokens, point, map_rect)

        # Attribution is part of the plate, not tooltip-only: Natural Earth is
        # public domain and a visible credit keeps the asset replaceable.
        painter.setPen(QPen(QColor(tokens.ink_3), 1))
        font = QFont(font_mapping()["font_mono"], 7)
        painter.setFont(font)
        painter.drawText(
            QRectF(border.left() + 6, border.bottom() - 13, border.width() - 12, 11),
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
            "Natural Earth 110m",
        )

    def _draw_marker_label(
        self, painter: QPainter, tokens: ThemeTokens, point: QPointF, map_rect: QRectF
    ) -> None:
        label = (self._region or "").upper()
        if not label:
            return
        font = QFont(font_mapping()["font_mono"], 7)
        painter.setFont(font)
        metrics = QFontMetrics(font)
        width = metrics.horizontalAdvance(label) + 8
        height = metrics.height() + 2
        left = point.x() + 9
        if left + width > map_rect.right():
            left = point.x() - 9 - width
        top = point.y() - height / 2
        if top < map_rect.top():
            top = map_rect.top()
        box = QRectF(left, top, width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tokens.paper_raised))
        painter.drawRect(box)
        painter.setPen(QPen(QColor(tokens.ink_2), 1))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, label)


__all__ = ["REGION_COORDS", "WorldMapPlate", "load_land_rings", "region_coords"]
