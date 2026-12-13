"""Offscreen screenshots of the M1 Entries/Sources pages with seeded data.

Not part of the test suite: it builds a throwaway workspace under the system temp
directory, seeds three entries (one uploaded, one draft, one disabled), mounts the
real controllers and grabs 1440x900 PNGs into ``docs/images/``.

Usage::

    .venv\\Scripts\\python.exe scripts\\capture_m1.py
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Screenshots must be deterministic: render the final motion state.
os.environ.setdefault("BSP_REDUCED_MOTION", "1")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
# The offscreen plugin ships no fonts; point it at the Windows font directory so
# the screenshot shows real text instead of tofu boxes.
if not os.environ.get("QT_QPA_FONTDIR"):
    _fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if _fonts.is_dir():
        os.environ["QT_QPA_FONTDIR"] = str(_fonts)

from PySide6.QtTest import QTest  # noqa: E402

from bucket_publisher.app import _bind_controllers, create_application, create_window  # noqa: E402
from bucket_publisher.domain.models import EntryStatus  # noqa: E402
from bucket_publisher.infrastructure.catalog import open_catalog  # noqa: E402
from bucket_publisher.infrastructure.config import TomlConfigStore, TomlUiSettings  # noqa: E402
from bucket_publisher.infrastructure.events.inproc_bus import InprocEventBus  # noqa: E402
from bucket_publisher.infrastructure.clock import SystemClock  # noqa: E402
from bucket_publisher.application.catalog_service import CatalogService  # noqa: E402
from bucket_publisher.application.entry_service import EntryService  # noqa: E402

DOCS_IMAGES = Path(__file__).resolve().parents[1] / "docs" / "images"


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="bsp_capture_"))
    app = create_application([])
    store = open_catalog(tmp / "workspace.sqlite")
    config = TomlConfigStore(tmp / "config.toml")
    ui = TomlUiSettings(tmp / "ui.toml")
    bus = InprocEventBus()
    clock = SystemClock()

    catalog = CatalogService(store, config, bus, clock)
    entries = EntryService(store, bus, clock)
    profile = catalog.create_profile(
        "local minio", "http://127.0.0.1:9000", "addons", "us-east-1"
    )
    catalog.set_active_profile(profile.id)

    now = datetime.now(timezone.utc)
    seeds = [
        ("maps/c1m1_hotel.vpk", "9f2c4d0b6a1e8c3f5d7b9a0c2e4f6a8b0c2d4e6f8a0b2c4d6e8f0a2b4c6d8e0f", EntryStatus.UPLOADED, True),
        ("maps/stu_campus_08.vpk", None, EntryStatus.DRAFT, False),
        ("materials/original_name.vpk", "7c1e" * 16, EntryStatus.UPLOADED, True),
    ]
    for key, sha, status, sync in seeds:
        entry = entries.create_entry(profile.id, key, sha256=sha, sync=sync)
        if status is EntryStatus.UPLOADED:
            # Promote for the screenshot through the repository (same path the
            # upload engine uses after Complete).
            def promote(session, entry_id=entry.id):
                current = session.entries.get(entry_id)
                assert current is not None
                updated = dataclasses.replace(
                    current, status=EntryStatus.UPLOADED, updated_at=now
                )
                return session.entries.update(updated, now=now)

            store.write(promote)

    # One real local file so the Upload page's plan is non-empty.
    local_file = tmp / "maps" / "c2m1_new.vpk"
    local_file.parent.mkdir(parents=True, exist_ok=True)
    local_file.write_bytes(b"VPK placeholder bytes for the plan screenshot\n" * 64)
    entries.create_entry(
        profile.id,
        "maps/c2m1_new.vpk",
        sync=True,
        local_path=str(local_file),
        size=local_file.stat().st_size,
        sha256="5e" * 32,
    )

    theme = os.environ.get("BSP_CAPTURE_THEME", "eye-care")
    window = create_window(theme=theme, language="zh-CN", settings=ui)
    entries_controller, sources_controller, upload_controller = _bind_controllers(
        window, store, config
    )
    window.resize(1440, 900)
    window.show()
    entries_controller.refresh()
    sources_controller.refresh()
    upload_controller.refresh()
    QTest.qWait(700)

    DOCS_IMAGES.mkdir(parents=True, exist_ok=True)
    window.router.views()[0].on_enter()
    QTest.qWait(4500)
    overview_png = DOCS_IMAGES / "m1-overview.png"
    window.grab().save(str(overview_png))
    print(f"overview -> {overview_png}")

    window.router.navigate("entries")
    QTest.qWait(800)
    entries_png = DOCS_IMAGES / "m1-entries.png"
    window.grab().save(str(entries_png))
    print(f"entries -> {entries_png}")

    window.router.navigate("sources")
    QTest.qWait(800)
    sources_png = DOCS_IMAGES / "m1-sources.png"
    window.grab().save(str(sources_png))
    print(f"sources -> {sources_png}")

    window.router.navigate("upload")
    QTest.qWait(2500)
    upload_png = DOCS_IMAGES / "m1-upload.png"
    window.grab().save(str(upload_png))
    print(f"upload -> {upload_png}")

    window.router.navigate("settings")
    QTest.qWait(4000)
    settings_png = DOCS_IMAGES / "m1-settings.png"
    window.grab().save(str(settings_png))
    print(f"settings -> {settings_png}")

    window.close()
    app.processEvents()
    store.close()
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
