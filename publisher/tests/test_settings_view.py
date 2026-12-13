"""``SettingsView``: sheet rendering, command signals and i18n behaviour.

The page is driven through its own widgets with a signal-compatible fake
controller and the real ``SettingsSnapshot``/``ExportPlan``/``ExportReport``
dataclasses, so the test fails if the model-side field names drift. The native
file dialog is always monkeypatched (no modal, no sleep).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QFileDialog, QLabel, QLineEdit, QWidget

from bucket_publisher.application.export_service import ExportPlan, ExportReport
from bucket_publisher.domain.models import BucketProfile, EntryStatus
from bucket_publisher.domain.validation import make_issue
from bucket_publisher.ui.controllers.settings_controller import SettingsSnapshot
from bucket_publisher.ui.views.settings import PATH_KEYS, SettingsView
from ui_fakes import make_entry, translator

EM_DASH = "—"


class TinyTranslator:
    """Deterministic translator: lets a test prove that text really changes."""

    def __init__(self, language: str, texts: dict[str, str] | None = None) -> None:
        self._language = language
        self._texts = dict(texts or {})

    def language(self) -> str:
        return self._language

    def tr(self, key: str, default: str, /, **params: object) -> str:
        text = self._texts.get(key, default)
        return text.format(**params) if params else text


class FakeSettingsController(QObject):
    """Signal-compatible stand-in for ``SettingsController`` (view tests)."""

    settingsLoaded = Signal(object)
    exportPreviewed = Signal(object)
    exportFinished = Signal(object)
    errorOccurred = Signal(object)
    busyChanged = Signal(bool)

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[object, ...]] = []

    def load(self) -> None:  # pragma: no cover - the view must never call it
        self.calls.append(("load",))

    def preview_export(self) -> None:  # pragma: no cover
        self.calls.append(("preview_export",))

    def export_now(self, path: str) -> None:  # pragma: no cover
        self.calls.append(("export_now", path))


def make_profile(**overrides: object) -> BucketProfile:
    values: dict[str, object] = {
        "name": "mirror",
        "endpoint": "https://s3.example.net",
        "region": "ap-east-1",
        "bucket": "l4d2-stage-mirror",
        "id": 7,
    }
    values.update(overrides)
    return BucketProfile(**values)  # type: ignore[arg-type]


def make_snapshot(
    profile: BucketProfile | None = None,
    counts: dict[EntryStatus, int] | None = None,
) -> SettingsSnapshot:
    counts = counts or {
        EntryStatus.DRAFT: 2,
        EntryStatus.UPLOADED: 5,
        EntryStatus.FAILED: 1,
        EntryStatus.DISABLED: 3,
    }
    return SettingsSnapshot(
        profile=profile,
        counts=counts,
        active_profile_id=profile.id if profile is not None else None,
    )


@pytest.fixture
def view(qtbot) -> SettingsView:
    widget = SettingsView(translator())
    qtbot.addWidget(widget)
    widget.show()
    return widget


@pytest.fixture
def fake_controller() -> FakeSettingsController:
    return FakeSettingsController()


def patch_save_dialog(monkeypatch, result: tuple[str, str]) -> list[dict[str, object]]:
    """Monkeypatch ``QFileDialog.getSaveFileName``; returns the recorded calls."""
    calls: list[dict[str, object]] = []

    def fake_save(parent, title, initial, filters):  # noqa: ANN001 - Qt signature
        calls.append(
            {"parent": parent, "title": title, "initial": initial, "filters": filters}
        )
        return result

    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(fake_save))
    return calls


# -- construction / sheet -------------------------------------------------
def test_sheet_head_stays_and_page_identity(view) -> None:
    assert view.page_id == "settings"
    assert view.page_index == 4
    assert view.kicker.text()
    assert view.title.text()
    assert view.subtitle.text()
    # The M0 placeholder card is gone.
    assert not view.findChildren(QWidget, "placeholderCard")
    assert view.findChildren(QWidget, "settingsBody")


def test_all_five_blocks_exist(view) -> None:
    cards = view.findChildren(QWidget, "settingsCard")
    danger = view.findChildren(QWidget, "settingsDangerCard")
    assert len(cards) == 4  # workspace, bucket, export, appearance
    assert len(danger) == 1  # danger zone
    # Title/meta stamps are translated text, never empty.
    for title in view.findChildren(QLabel, "settingsCardTitle"):
        assert title.text()
    for meta in view.findChildren(QLabel, "settingsCardMeta"):
        assert meta.text()


def test_constructible_without_controller(qtbot) -> None:
    widget = SettingsView(translator())
    qtbot.addWidget(widget)
    assert widget.controller is None
    assert widget.preview_button.isEnabled()
    assert widget.export_button.isEnabled()
    assert widget.reload_button.isEnabled()
    assert widget.clear_button.isEnabled()


# -- injected paths / appearance -----------------------------------------
def test_font_button_is_the_only_type_scale_control(view) -> None:
    assert "1.00" in view.font_button.text()
    assert view._font_scale == "standard"
    view._choose_font("compact")
    assert view._font_scale == "compact"
    assert "0.94" in view.font_button.text()


def test_set_paths_renders_every_path(view) -> None:
    view.set_paths(
        {
            "data_dir": "C:/data",
            "workspace_db": "C:/data/workspace.sqlite",
            "log_path": "C:/data/logs/publisher.log",
            "export_dir": "C:/out",
        }
    )
    assert view._path_edits["data_dir"].text() == "C:/data"
    assert view._path_edits["workspace_db"].text() == "C:/data/workspace.sqlite"
    assert view._path_edits["log_path"].text() == "C:/data/logs/publisher.log"
    assert view._path_edits["export_dir"].text() == "C:/out"
    assert view._path_edits["log_path"].toolTip().endswith("publisher.log")


def test_set_paths_accepts_path_objects_and_missing_keys(view) -> None:
    view.set_paths({"data_dir": Path("C:/data")})
    assert view._path_edits["data_dir"].text() == str(Path("C:/data"))
    for key in PATH_KEYS:
        if key != "data_dir":
            assert view._path_edits[key].text() == EM_DASH


def test_set_appearance_resolves_labels(view) -> None:
    view.set_appearance(language="zh-CN", theme="eye-care")
    zh = view._translator
    assert view._appearance_values["language"].text() == zh.tr("lang.menu.zh", "zh-CN")
    assert view._appearance_values["theme"].text() == zh.tr("theme.eye_care", "EYE-CARE")
    assert view._appearance_values["theme"].text().upper() != EM_DASH


# -- snapshot -------------------------------------------------------------
def test_apply_snapshot_renders_bucket_and_counts(view) -> None:
    view.apply_snapshot(make_snapshot(make_profile()))
    assert view._bucket_edits["name"].text() == "mirror"
    assert view._bucket_edits["endpoint"].text() == "https://s3.example.net"
    assert view._bucket_edits["bucket"].text() == "l4d2-stage-mirror"
    assert view._bucket_edits["region"].text() == "ap-east-1"
    assert not view.bucket_empty.isVisibleTo(view)
    text = view.counts_label.text()
    assert "11" in text and "5" in text and "3" in text
    assert view.counts_label.isVisibleTo(view)


def test_apply_snapshot_without_profile_shows_empty_state(view) -> None:
    view.apply_snapshot(make_snapshot(None, counts={}))
    assert view.bucket_empty.isVisibleTo(view)
    assert view.bucket_empty.text()
    assert not view.counts_label.isVisibleTo(view)
    for edit in view._bucket_edits.values():
        assert edit.text() == EM_DASH


def test_apply_snapshot_accepts_duck_typed_snapshot(view) -> None:
    from types import SimpleNamespace

    view.apply_snapshot(
        SimpleNamespace(profile=make_profile(name="duck"), counts={"draft": 1})
    )
    assert view._bucket_edits["name"].text() == "duck"
    assert "1" in view.counts_label.text()


# -- export plan / report -------------------------------------------------
def test_apply_export_plan_renders_summary(view) -> None:
    plan = ExportPlan(profile_id=7, entries=(make_entry(1), make_entry(2)), excluded=4)
    view.apply_export_plan(plan)
    summary = view.plan_summary.text()
    assert "2" in summary and "4" in summary
    assert not view.plan_issues.isVisibleTo(view)
    assert view.export_button.isEnabled()
    assert view.export_button.toolTip() == ""


def test_blocking_plan_disables_export_and_shows_issues(view, monkeypatch) -> None:
    plan = ExportPlan(
        profile_id=7,
        entries=(make_entry(1),),
        issues=(make_issue("DEST_CONFLICT_DUPLICATE"),),
        blocking=True,
        blocking_entry_ids=(1,),
    )
    view.apply_export_plan(plan)
    assert not view.export_button.isEnabled()
    assert view.export_button.toolTip()
    assert view.plan_issues.isVisibleTo(view)
    assert view.plan_issues.text()

    calls = patch_save_dialog(monkeypatch, ("C:/out/sync_map.toml", ""))
    view.export_button.click()
    assert calls == []  # disabled button opens no dialog


def test_apply_export_report_renders_last_export_meta(view) -> None:
    report = ExportReport(
        entries=3,
        sha256="a" * 64,
        path="C:/out/sync_map.toml",
        size=2048,
    )
    view.apply_export_report(report)
    assert view._export_values["path"].text() == "C:/out/sync_map.toml"
    assert view._export_values["sha"].text() == "a" * 64
    assert view._export_values["size"].text() == "2.0 KiB"
    assert view._export_values["recorded"].text() != EM_DASH
    assert view.result_frame.isVisibleTo(view)
    assert view.result_frame.property("state") == "ok"
    assert "3" in view.result_text.text()


def test_apply_export_report_recovers_from_a_blocked_plan(view) -> None:
    view.apply_export_plan(
        ExportPlan(
            profile_id=7,
            entries=(make_entry(1),),
            issues=(make_issue("EXPORT_EMPTY"),),
            blocking=True,
        )
    )
    assert not view.export_button.isEnabled()
    view.apply_export_report(
        ExportReport(entries=1, sha256="b" * 64, path="C:/out/sync_map.toml", size=12)
    )
    assert view.export_button.isEnabled()


# -- issues / busy --------------------------------------------------------
def test_show_issues_renders_and_clears_the_banner(view) -> None:
    view.show_issues((make_issue("EXPORT_EMPTY"),))
    assert view.banner.isVisibleTo(view)
    assert view.banner_text.text()
    assert view.banner.property("tone") == "error"

    view.show_issues(())
    assert not view.banner.isVisibleTo(view)
    assert view.banner_text.text() == ""


def test_set_busy_toggles_the_track_and_buttons(view) -> None:
    view.set_busy(True)
    assert view.busy.isVisibleTo(view)
    assert not view.preview_button.isEnabled()
    assert not view.reload_button.isEnabled()
    assert not view.export_button.isEnabled()

    view.set_busy(False)
    assert not view.busy.isVisibleTo(view)
    assert view.preview_button.isEnabled()
    assert view.reload_button.isEnabled()
    assert view.export_button.isEnabled()


# -- commands -------------------------------------------------------------
def test_preview_button_emits_only(view) -> None:
    emitted: list[bool] = []
    view.previewRequested.connect(lambda: emitted.append(True))
    view.preview_button.click()
    assert emitted == [True]


def test_reload_button_and_on_enter_emit_reload_requested(view) -> None:
    emitted: list[bool] = []
    view.reloadRequested.connect(lambda: emitted.append(True))
    view.reload_button.click()
    view.on_enter()
    assert emitted == [True, True]


def test_buckets_button_emits_navigation(view) -> None:
    emitted: list[bool] = []
    view.bucketsRequested.connect(lambda: emitted.append(True))
    view.buckets_button.click()
    assert emitted == [True]


def test_clear_button_emits_clear_requested_only(view, fake_controller) -> None:
    view.bind_controller(fake_controller)
    emitted: list[bool] = []
    view.clearRequested.connect(lambda: emitted.append(True))
    view.clear_button.click()
    assert emitted == [True]
    assert fake_controller.calls == []


def test_export_button_asks_for_a_path_and_emits_it(view, monkeypatch) -> None:
    view.set_paths({"export_dir": "C:/out"})
    calls = patch_save_dialog(monkeypatch, ("C:/out/server/sync_map.toml", ""))
    emitted: list[str] = []
    view.exportRequested.connect(emitted.append)

    view.export_button.click()

    assert emitted == ["C:/out/server/sync_map.toml"]
    assert len(calls) == 1
    initial = Path(str(calls[0]["initial"]))
    assert initial.name == "sync_map.toml"
    assert initial.parent == Path("C:/out")
    assert calls[0]["title"] and calls[0]["filters"]


def test_export_cancel_emits_nothing(view, monkeypatch) -> None:
    calls = patch_save_dialog(monkeypatch, ("", ""))
    emitted: list[str] = []
    view.exportRequested.connect(emitted.append)

    view.export_button.click()

    assert emitted == []
    assert len(calls) == 1


def test_view_never_calls_the_controller(view, fake_controller, monkeypatch) -> None:
    """Strict MVC: the view renders and emits; commands are the lead's wiring."""
    view.bind_controller(fake_controller)
    patch_save_dialog(monkeypatch, ("C:/out/sync_map.toml", ""))

    view.preview_button.click()
    view.reload_button.click()
    view.on_enter()
    view.export_button.click()
    view.clear_button.click()

    assert fake_controller.calls == []


# -- controller binding ---------------------------------------------------
def test_bind_controller_renders_controller_signals(
    view, fake_controller
) -> None:
    view.bind_controller(fake_controller)
    assert view.controller is fake_controller

    fake_controller.settingsLoaded.emit(make_snapshot(make_profile(name="bound")))
    assert view._bucket_edits["name"].text() == "bound"

    fake_controller.exportPreviewed.emit(
        ExportPlan(profile_id=7, entries=(make_entry(1),), excluded=2)
    )
    assert "1" in view.plan_summary.text()

    fake_controller.exportFinished.emit(
        ExportReport(entries=1, sha256="c" * 64, path="C:/out/sync_map.toml", size=1)
    )
    assert view.result_frame.isVisibleTo(view)

    fake_controller.errorOccurred.emit((make_issue("STORE_IO"),))
    assert view.banner.isVisibleTo(view)

    fake_controller.busyChanged.emit(True)
    assert view.busy.isVisibleTo(view)
    fake_controller.busyChanged.emit(False)
    assert not view.busy.isVisibleTo(view)


# -- i18n -----------------------------------------------------------------
def test_retranslate_keeps_widgets_and_rerenders_text(view) -> None:
    view.set_paths({"data_dir": "C:/data", "export_dir": "C:/out"})
    view.apply_snapshot(make_snapshot(make_profile(name="mirror")))
    view.apply_export_report(
        ExportReport(entries=2, sha256="d" * 64, path="C:/out/sync_map.toml", size=5)
    )

    widgets = (
        view.preview_button,
        view.export_button,
        view.reload_button,
        view.clear_button,
        view.buckets_button,
        view.counts_label,
        view.result_frame,
        view.banner,
        view._path_edits["data_dir"],
    )
    before_texts = [button.text() for button in widgets[:5]]
    before_widget_count = len(view.findChildren(QWidget))

    english = TinyTranslator(
        "en-US",
        {
            "settings.action.reload": "RELOAD (EN)",
            "settings.export.action.preview": "PLAN (EN)",
            "settings.export.action.export": "EXPORT (EN)",
            "settings.bucket.action": "BUCKETS (EN)",
            "settings.danger.action": "CLEAR (EN)",
            "page.settings.title": "SETTINGS / EXPORT (EN)",
        },
    )
    view.retranslate(english)  # type: ignore[arg-type]

    assert widgets == (
        view.preview_button,
        view.export_button,
        view.reload_button,
        view.clear_button,
        view.buckets_button,
        view.counts_label,
        view.result_frame,
        view.banner,
        view._path_edits["data_dir"],
    )
    assert len(view.findChildren(QWidget)) == before_widget_count
    after_texts = [button.text() for button in widgets[:5]]
    assert after_texts == [
        "PLAN (EN)",
        "EXPORT (EN)",
        "RELOAD (EN)",
        "CLEAR (EN)",
        "BUCKETS (EN)",
    ]
    assert after_texts != before_texts
    # Dynamic data survives the language switch.
    assert view._bucket_edits["name"].text() == "mirror"
    assert view._path_edits["data_dir"].text() == "C:/data"
    assert "11" in view.counts_label.text()
    assert view.result_frame.isVisibleTo(view)
    assert view.title.text() == english.tr(
        "page.settings.title", "SETTINGS / EXPORT"
    )


def test_retranslate_does_not_duplicate_widgets(qtbot) -> None:
    widget = SettingsView(translator())
    qtbot.addWidget(widget)
    before = len(widget.findChildren(QWidget))
    for language in ("en-US", "zh-CN", "en-US"):
        widget.retranslate(translator(language))
    assert len(widget.findChildren(QWidget)) == before


# -- style fragment + layering guards ------------------------------------
def test_settings_fragment_is_scoped_and_resolvable(repo_root: Path) -> None:
    from bucket_publisher.ui.theme.qss import (
        load_stylesheet_text,
        unresolved_placeholders,
    )

    fragment = (
        repo_root
        / "src"
        / "bucket_publisher"
        / "resources"
        / "styles"
        / "settings.qss.tmpl"
    )
    text = fragment.read_text(encoding="utf-8")
    assert unresolved_placeholders(text) == []
    assert "border-radius" not in text
    assert "box-shadow" not in text
    assert "1px" in text

    body = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    # Protect ``${fs_*}/$token`` placeholders: their braces are not rule blocks.
    body = re.sub(r"\$\{?[A-Za-z0-9_]+\}?", "TOKEN", body)
    selectors = [group.strip() for group in re.findall(r"([^{}]+)\{", body)]
    assert selectors
    for selector_list in selectors:
        for selector in selector_list.split(","):
            selector = selector.strip()
            assert selector.startswith("#settings") or "#settings" in selector, selector
    # The loader really concatenates the fragment after the base template.
    assert "settingsCardTitle" in load_stylesheet_text()


def test_every_settings_object_name_is_styled(qtbot, repo_root: Path) -> None:
    widget = SettingsView(translator())
    qtbot.addWidget(widget)
    fragment = (
        repo_root
        / "src"
        / "bucket_publisher"
        / "resources"
        / "styles"
        / "settings.qss.tmpl"
    ).read_text(encoding="utf-8")
    names = {
        child.objectName()
        for child in widget.findChildren(QWidget)
        if child.objectName().startswith("settings")
    }
    assert names
    missing = sorted(name for name in names if f"#{name}" not in fragment)
    assert missing == []


def test_view_has_no_backend_imports(repo_root: Path) -> None:
    source_path = (
        repo_root
        / "src"
        / "bucket_publisher"
        / "ui"
        / "views"
        / "settings.py"
    )
    source = source_path.read_text(encoding="utf-8")
    assert "sqlite3" not in source
    assert "boto3" not in source
    tree = ast.parse(source, filename=str(source_path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.level:
                assert not node.module.startswith(("infrastructure", "plugins"))
            else:
                imported.add(node.module.split(".")[0])
    assert imported <= {
        "__future__",
        "datetime",
        "pathlib",
        "typing",
        "PySide6",
    }, imported


def test_view_is_qt_signal_based(view) -> None:
    for name in (
        "reloadRequested",
        "previewRequested",
        "exportRequested",
        "clearRequested",
        "bucketsRequested",
    ):
        assert hasattr(view, name)
    assert isinstance(view._path_edits["data_dir"], QLabel)
    assert isinstance(view.counts_label, QLabel)
