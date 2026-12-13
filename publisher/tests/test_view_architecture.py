"""Executable view-layer architecture (see docs/VIEW-ARCHITECTURE.md)."""

from __future__ import annotations

import inspect
import pkgutil
import re
from pathlib import Path

import pytest

from bucket_publisher.ui import format as ui_format
from bucket_publisher.ui.components import Banner, SectionHead, StatTile, StatusPill
from bucket_publisher.ui.theme.qss import fragments_dir, unresolved_placeholders
from bucket_publisher.ui.views.base import PageBase

REPO = Path(__file__).resolve().parents[1]
PKG = REPO / "src" / "bucket_publisher"
VIEWS = PKG / "ui" / "views"


def _view_modules():
    import bucket_publisher.ui.views as package

    return [
        module
        for module in pkgutil.iter_modules(package.__path__)
        if not module.name.startswith("_")
    ]


def _pages() -> list[type[PageBase]]:
    import importlib

    pages: list[type[PageBase]] = []
    for module_info in _view_modules():
        module = importlib.import_module(f"bucket_publisher.ui.views.{module_info.name}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if obj is PageBase or not issubclass(obj, PageBase):
                continue
            if obj.__module__ != module.__name__:
                continue
            pages.append(obj)
    return pages


def test_every_page_uses_build_body() -> None:
    pages = _pages()
    assert len(pages) == 5
    for page in pages:
        assert page.build_body is not PageBase.build_body, page.__name__
        assert not hasattr(page, "_build_placeholder_card")
        assert page.page_id and page.title_key and page.subtitle_key


def test_pages_have_no_inline_styling_or_local_helpers() -> None:
    offenders: list[str] = []
    for path in VIEWS.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for needle in ("setStyleSheet(", "def _repolish(", "def _format_bytes(", "def _short_sha("):
            if needle in text:
                offenders.append(f"{path.name}: {needle}")
    assert not offenders, "\n".join(offenders)


def test_page_base_has_no_placeholder_dead_code() -> None:
    text = (VIEWS / "base.py").read_text(encoding="utf-8")
    assert "placeholderCard" not in text
    assert "placeholder.title" not in text


def test_view_modules_do_not_reach_into_backends() -> None:
    forbidden = ("sqlite3", "boto3", "botocore", "tomlkit", "bucket_publisher.infrastructure")
    offenders: list[str] = []
    for path in VIEWS.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for needle in forbidden:
            if needle in text:
                offenders.append(f"{path.name}: {needle}")
    assert not offenders, "\n".join(offenders)


def test_shared_components_are_imported_from_components_package() -> None:
    offenders: list[str] = []
    for path in VIEWS.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "from ..widgets.field" in text:
            offenders.append(path.name)
    assert not offenders, "\n".join(offenders)
    # The shim still exists for third-party/user code, but pages use the package.
    for component in (Banner, SectionHead, StatTile, StatusPill):
        assert component.__module__ == "bucket_publisher.ui.components.field"


def test_format_helpers_are_centralised() -> None:
    assert ui_format.format_bytes(1024) == "1.0 KiB"
    assert ui_format.format_bytes(None) == ui_format.EM_DASH
    assert "…" in ui_format.short_sha("a" * 64)
    assert len(ui_format.elide_middle("abcdefghij", 7)) == 7


def test_page_fragments_are_scoped_and_resolvable() -> None:
    directory = fragments_dir()
    fragments = sorted(directory.glob("*.qss.tmpl"))
    assert {path.stem.split(".")[0] for path in fragments} >= {
        "buckets",
        "entries",
        "overview",
        "settings",
        "shell",
        "upload",
    }
    for path in fragments:
        text = path.read_text(encoding="utf-8")
        assert unresolved_placeholders(text) == [], path.name
        assert "$" in text  # tokens are used, not hard-coded colours
        assert "#" in text
    # Page fragments must not restyle the whole application.
    for path in fragments:
        clean = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
        selectors = re.findall(r"(?m)^([^@/\s][^{]*)\{", clean)
        for selector in selectors:
            first = selector.strip().split(",")[0].strip()
            assert "#" in first, f"{path.name}: global selector {first!r}"
