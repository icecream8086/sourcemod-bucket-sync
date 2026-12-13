"""World-map plate: asset loading, region lookup and marker state."""

from __future__ import annotations

from bucket_publisher.ui.i18n.translator import Translator
from bucket_publisher.ui.theme.tokens import tokens_for
from bucket_publisher.ui.widgets.world_map import (
    WorldMapPlate,
    load_land_rings,
    region_coords,
)


def test_land_asset_loads() -> None:
    rings = load_land_rings()
    assert len(rings) > 50
    assert all(len(ring) >= 3 for ring in rings)


def test_region_lookup() -> None:
    assert region_coords("us-east-1") is not None
    assert region_coords("EU-CENTRAL-1") is not None
    assert region_coords("auto") is None
    assert region_coords("moon-1") is None
    assert region_coords(None) is None


def test_plate_marker_state(qtbot) -> None:  # type: ignore[no-untyped-def]
    translator = Translator()
    plate = WorldMapPlate(translator)
    qtbot.addWidget(plate)
    plate.set_tokens(tokens_for("default"))
    plate.resize(260, 170)

    assert plate.bucket_region() is None
    plate.set_bucket("eu-central-1")
    assert plate.bucket_region() == "eu-central-1"
    plate.set_bucket("auto")
    assert plate.bucket_region() == "auto"

    plate.grab()  # paint path must not raise with / without a marker
