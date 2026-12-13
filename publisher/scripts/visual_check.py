"""Headless visual check for the PySide6 app (the Qt analogue of a headless browser).

Boots the real composition root offscreen, seeds a disposable workspace, walks
every page and theme, and writes deterministic 1440x900 PNGs. It also fails on
conditions a screenshot alone would hide:

* the rendered stylesheet still contains an unresolved ``$token``;
* the translator reports missing locale keys;
* a captured image is blank (too few colours);
* an optional baseline differs by more than the threshold.

Usage::

    .venv\\Scripts\\python.exe scripts\\visual_check.py
    .venv\\Scripts\\python.exe scripts\\visual_check.py --themes eye-care,dark
    .venv\\Scripts\\python.exe scripts\\visual_check.py --update   # write baselines

Exit code 0 = all checks passed, 1 = a visual/contract regression, 2 = the
harness itself could not run.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Screenshots must be deterministic: render the final motion state.
os.environ.setdefault("BSP_REDUCED_MOTION", "1")
os.environ.setdefault("QT_SCALE_FACTOR", "1")
if not os.environ.get("QT_QPA_FONTDIR"):
    _fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if _fonts.is_dir():
        os.environ["QT_QPA_FONTDIR"] = str(_fonts)

from PySide6.QtCore import Qt, qInstallMessageHandler  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from bucket_publisher.app import _bind_controllers, create_application, create_window  # noqa: E402
from bucket_publisher.domain.models import EntryStatus  # noqa: E402
from bucket_publisher.infrastructure.catalog import open_catalog  # noqa: E402
from bucket_publisher.infrastructure.config import TomlConfigStore, TomlUiSettings  # noqa: E402
from bucket_publisher.infrastructure.clock import SystemClock  # noqa: E402
from bucket_publisher.infrastructure.events.inproc_bus import InprocEventBus  # noqa: E402
from bucket_publisher.application.catalog_service import CatalogService  # noqa: E402
from bucket_publisher.application.entry_service import EntryService  # noqa: E402

PAGES: tuple[str, ...] = ("overview", "entries", "upload", "sources", "settings")
THEMES: tuple[str, ...] = ("eye-care", "dark", "default")
SIZE = (1440, 900)
DEFAULT_BASELINE = ROOT / "docs" / "visual" / "baseline"


# --------------------------------------------------------------------------- #
# deterministic fixture
# --------------------------------------------------------------------------- #
def seed_workspace(tmp: Path) -> tuple[object, object, object]:
    """Create a small but representative workspace; same bytes on every run."""
    store = open_catalog(tmp / "workspace.sqlite")
    config = TomlConfigStore(tmp / "config.toml")
    bus = InprocEventBus()
    clock = SystemClock()
    catalog = CatalogService(store, config, bus, clock)
    entries = EntryService(store, bus, clock)

    profile = catalog.create_profile(
        "local minio", "http://127.0.0.1:9000", "addons", "us-east-1"
    )
    catalog.set_active_profile(profile.id)

    stamps = (
        ("maps/c1m1_hotel.vpk", EntryStatus.UPLOADED, True),
        ("maps/stu_campus_08.vpk", EntryStatus.DRAFT, False),
        ("materials/original_name.vpk", EntryStatus.UPLOADED, True),
        ("maps/dead_air_mall_remake.vpk", EntryStatus.FAILED, True),
        ("maps/cold_stream_v2.vpk", EntryStatus.DISABLED, False),
    )
    now = datetime.now(timezone.utc)
    for index, (key, status, sync) in enumerate(stamps):
        sha = hashlib.sha256(key.encode("utf-8")).hexdigest()
        entry = entries.create_entry(
            profile.id, key, sha256=sha, sync=sync, size=1024 * (index + 1)
        )
        if status is EntryStatus.UPLOADED:
            def promote(session, entry_id=entry.id):
                current = session.entries.get(entry_id)
                assert current is not None
                updated = dataclasses.replace(
                    current, status=EntryStatus.UPLOADED, updated_at=now
                )
                return session.entries.update(updated, now=now)

            store.write(promote)
    return store, config, profile


# --------------------------------------------------------------------------- #
# image helpers (Qt only; no Pillow/numpy in the venv)
# --------------------------------------------------------------------------- #
def _small_bytes(image: QImage) -> bytes:
    scaled = image.scaled(
        160,
        100,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    ).convertToFormat(QImage.Format.Format_RGB32)
    return bytes(scaled.constBits())


def _unique_colours(image: QImage) -> int:
    raw = _small_bytes(image)
    pixels = {raw[index : index + 4] for index in range(0, len(raw), 4)}
    return len(pixels)


def _difference_ratio(current: QImage, baseline: QImage) -> float:
    if (current.width(), current.height()) != (baseline.width(), baseline.height()):
        return 1.0
    left = _small_bytes(current)
    right = _small_bytes(baseline)
    total = len(left) // 4
    changed = sum(
        1
        for index in range(0, len(left), 4)
        if left[index : index + 4] != right[index : index + 4]
    )
    return changed / total


# --------------------------------------------------------------------------- #
# capture
# --------------------------------------------------------------------------- #
class _Messages:
    def __init__(self) -> None:
        self.items: list[str] = []

    def handler(self, _mode, _context, message: str) -> None:
        self.items.append(str(message))


def _wait_idle(view, timeout_ms: int = 8000) -> None:
    """Wait until the page controller has no queued work (max ``timeout_ms``)."""
    controller = getattr(view, "controller", None)
    deadline = 0
    while deadline < timeout_ms:
        pending = getattr(controller, "pending", 0) if controller is not None else 0
        if not pending:
            break
        QTest.qWait(50)
        deadline += 50
    QTest.qWait(250)


def _capture_pages(
    window,
    out_dir: Path,
    theme: str,
    pages: tuple[str, ...],
    messages: _Messages,
) -> dict[str, QImage]:
    images: dict[str, QImage] = {}
    views = {view.page_id: view for view in window.router.views()}
    for page in pages:
        view = views.get(page)
        if view is None:
            continue
        window.router.navigate(page)
        hook = getattr(view, "on_enter", None)
        if callable(hook):
            hook()
        _wait_idle(view)
        image = window.grab().toImage()
        images[page] = image
        target = out_dir / f"{theme}-{page}.png"
        if not image.save(str(target)):
            raise RuntimeError(f"could not save {target}")
    return images


def run(args: argparse.Namespace) -> int:
    out_dir = Path(args.out).resolve()
    baseline_dir = Path(args.baseline).resolve() if args.baseline else None
    if args.update and baseline_dir is None:
        baseline_dir = DEFAULT_BASELINE
    if args.update and baseline_dir is not None:
        baseline_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    themes = tuple(item.strip() for item in args.themes.split(",") if item.strip())
    pages = tuple(item.strip() for item in args.pages.split(",") if item.strip())
    unknown = [item for item in themes + pages if item not in THEMES + PAGES]
    if unknown:
        print(f"error: unknown theme/page: {', '.join(unknown)}", file=sys.stderr)
        return 2

    messages = _Messages()
    previous = qInstallMessageHandler(messages.handler)
    tmp = Path(tempfile.mkdtemp(prefix="bsp_visual_"))
    results: list[dict[str, object]] = []
    failures: list[str] = []
    try:
        create_application([])
        store, config, _profile = seed_workspace(tmp)
        try:
            for theme in themes:
                ui_path = tmp / f"ui-{theme}.toml"
                window = create_window(
                    theme=theme, language="zh-CN", settings=TomlUiSettings(ui_path)
                )
                _bind_controllers(window, store, config)
                window.resize(*SIZE)
                window.show()
                QApplication.processEvents()
                images = _capture_pages(window, out_dir, theme, pages, messages)
                missing = sorted(window.translator.missing_keys())
                if missing:
                    failures.append(f"{theme}: missing i18n keys: {', '.join(missing)}")
                for page, image in images.items():
                    colours = _unique_colours(image)
                    record = {
                        "theme": theme,
                        "page": page,
                        "path": str(out_dir / f"{theme}-{page}.png"),
                        "size": [image.width(), image.height()],
                        "colours": colours,
                    }
                    if (image.width(), image.height()) != SIZE:
                        failures.append(
                            f"{theme}/{page}: size {image.width()}x{image.height()} != {SIZE[0]}x{SIZE[1]}"
                        )
                    if colours < 12:
                        failures.append(f"{theme}/{page}: image looks blank ({colours} colours)")
                    if baseline_dir is not None and not args.update:
                        baseline_path = baseline_dir / f"{theme}-{page}.png"
                        if baseline_path.exists():
                            baseline = QImage(str(baseline_path))
                            ratio = _difference_ratio(image, baseline)
                            record["diff_ratio"] = round(ratio, 5)
                            if ratio > args.threshold:
                                failures.append(
                                    f"{theme}/{page}: diff {ratio:.2%} > {args.threshold:.2%}"
                                )
                    results.append(record)
                window.close()
                QApplication.processEvents()
        finally:
            store.close()

        if args.update and baseline_dir is not None:
            for record in results:
                shutil.copyfile(record["path"], baseline_dir / Path(record["path"]).name)
            print(f"baselines updated: {baseline_dir}")

        stylesheet = QApplication.instance().styleSheet() if QApplication.instance() else ""
        if "$" in stylesheet:
            failures.append("stylesheet contains an unresolved $token")
        bad_messages = [
            message
            for message in messages.items
            if "Could not parse stylesheet" in message
            or "Unknown property" in message
        ]
        if bad_messages:
            failures.extend(f"Qt: {message}" for message in bad_messages[:5])

        summary = {
            "schema": 1,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "size": list(SIZE),
            "themes": list(themes),
            "pages": list(pages),
            "captures": results,
            "failures": failures,
        }
        report = out_dir / "visual-report.json"
        report.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"captures: {len(results)}  failures: {len(failures)}  report: {report}")
        for failure in failures:
            print(f"  FAIL {failure}")
        return 0 if not failures else 1
    finally:
        qInstallMessageHandler(previous)
        shutil.rmtree(tmp, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(ROOT / "docs" / "visual" / "current"))
    parser.add_argument("--baseline", default=None)
    parser.add_argument("--update", action="store_true", help="write the baseline set")
    parser.add_argument("--themes", default=",".join(THEMES))
    parser.add_argument("--pages", default=",".join(PAGES))
    parser.add_argument("--threshold", type=float, default=0.005)
    return parser


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
