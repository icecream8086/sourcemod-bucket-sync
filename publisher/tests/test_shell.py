"""Shell acceptance: geometry, rail, Ctrl+2, language, theme, margin breakpoint."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from bucket_publisher.constants import (
    CHROME_HEIGHT,
    MARGIN_BREAKPOINT,
    MARGIN_WIDTH,
    RAIL_WIDTH,
    SETTINGS_KEY_FONT_SCALE,
    SETTINGS_KEY_LANGUAGE,
    SETTINGS_KEY_THEME,
    WINDOW_DEFAULT_HEIGHT,
    WINDOW_DEFAULT_WIDTH,
    WINDOW_MIN_HEIGHT,
    WINDOW_MIN_WIDTH,
)
from bucket_publisher.domain.events import LocaleChanged
from bucket_publisher.ui.theme.tokens import THEMES, ThemeMode


def test_window_size_is_1440x900(window) -> None:
    assert window.size().width() == WINDOW_DEFAULT_WIDTH == 1440
    assert window.size().height() == WINDOW_DEFAULT_HEIGHT == 900


def test_window_minimum_size_is_1280x800(window) -> None:
    minimum = window.minimumSize()
    assert (minimum.width(), minimum.height()) == (WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
    assert (minimum.width(), minimum.height()) == (1280, 800)


def test_shell_layout_metrics(window) -> None:
    assert window.shell.chrome.height() == CHROME_HEIGHT == 64
    assert window.shell.rail.width() == RAIL_WIDTH == 244
    assert window.margin.width() == MARGIN_WIDTH == 300
    assert window.statusBar() is not None
    assert window.statusBar().height() == 30


def test_rail_has_five_numbered_sheets(window) -> None:
    items = window.rail.items()
    assert window.rail.count() == 5
    assert [item.number_text for item in items] == ["01", "02", "03", "04", "05"]
    assert len({item.name_text for item in items}) == 5


def test_router_has_five_pages(window) -> None:
    assert window.router.count() == 5
    assert window.router.page_ids() == (
        "overview",
        "entries",
        "upload",
        "sources",
        "settings",
    )


def test_ctrl_2_switches_to_entries(window, qtbot) -> None:
    assert window.router.currentIndex() == 0
    qtbot.keyClick(window, Qt.Key.Key_2, Qt.KeyboardModifier.ControlModifier)
    assert window.router.currentIndex() == 1
    assert window.router.current_page_id() == "entries"
    assert window.rail.current_index() == 1


def test_page_enter_hook_is_called_on_navigation(window) -> None:
    calls: list[str] = []
    entries_view = window.router.views()[1]
    entries_view.on_enter = lambda: calls.append("entries")  # type: ignore[method-assign]

    assert window.router.navigate("entries") is True
    assert calls == ["entries"]


def test_rail_click_navigates_router(window) -> None:
    window.rail.set_current_index(3, emit=True)
    assert window.router.currentIndex() == 3
    assert window.rail.items()[3].property("selected") is True
    assert window.rail.items()[0].property("selected") is False


def test_language_switch_updates_title_and_pages(window) -> None:
    before_title = window.windowTitle()
    before_page = window.router.views()[0].title.text()

    window.set_language("en-US")

    assert window.translator.language() == "en-US"
    assert window.windowTitle() != before_title
    assert window.windowTitle().startswith("Bucket Sync")
    assert window.router.views()[0].title.text() == "OVERVIEW"
    assert window.router.views()[0].title.text() != before_page
    assert window.rail.items()[1].name_text == "ENTRIES"

    window.set_language("zh-CN")
    assert window.windowTitle() == before_title
    assert window.router.views()[0].title.text() == before_page


def test_language_preference_is_persisted(window, ui_settings) -> None:
    assert ui_settings.value(SETTINGS_KEY_LANGUAGE) == "zh-CN"
    window.set_language("en-US")
    assert ui_settings.value(SETTINGS_KEY_LANGUAGE) == "en-US"


def test_injected_preference_writer_defers_persistence(window, ui_settings) -> None:
    seen: list[tuple[str, object]] = []
    window.set_preference_writer(lambda key, value: seen.append((key, value)))
    window.set_theme("dark")
    window.set_language("en-US")
    assert seen == [
        (SETTINGS_KEY_THEME, "dark"),
        (SETTINGS_KEY_LANGUAGE, "en-US"),
    ]
    # The injected writer owns persistence; the synchronous fallback did not run.
    assert ui_settings.value(SETTINGS_KEY_THEME) != "dark"


def test_font_scale_reapplies_type_tokens(window, ui_settings) -> None:
    standard = window.tokens().fs_body
    window.set_font_scale("comfortable")
    assert window.font_scale() == "comfortable"
    assert window.tokens().fs_body > standard
    assert ui_settings.value(SETTINGS_KEY_FONT_SCALE) == "comfortable"
    window.set_font_scale("compact")
    assert window.tokens().fs_body < standard


def test_rail_has_theme_survey_grid(window) -> None:
    overlay = window.rail._grid_overlay
    assert overlay is not None
    assert overlay.step == 22
    window.set_theme("dark")
    assert overlay._color.alpha() > 0
    window.set_theme("eye-care")
    assert overlay._color.alpha() == 13


def test_theme_switch_rewrites_stylesheet(window) -> None:
    digits = THEMES["dark"].paper.upper()
    window.set_theme("dark")
    stylesheet = QApplication.instance().styleSheet()
    assert digits in stylesheet
    assert window.tokens().key == "dark"
    assert window.theme_mode().value == "dark"
    assert window.chrome.theme_button.text() != ""

    window.set_theme("eye-care")
    eye_stylesheet = QApplication.instance().styleSheet()
    assert THEMES["eye-care"].paper.upper() in eye_stylesheet
    assert THEMES["dark"].paper.upper() not in eye_stylesheet


def test_stylesheet_has_no_unresolved_placeholder(window) -> None:
    window.set_theme("default")
    assert "$" not in QApplication.instance().styleSheet()


def test_theme_preference_is_persisted(window, ui_settings) -> None:
    window.set_theme("eye-care")
    assert ui_settings.value(SETTINGS_KEY_THEME) == "eye-care"


def test_theme_menu_marks_current_mode(window) -> None:
    window.set_theme("dark", persist=False)
    checked = [mode for mode, action in window.chrome._theme_actions.items() if action.isChecked()]
    assert [mode.value for mode in checked] == ["dark"]


def test_theme_menu_has_four_exclusive_entries(window) -> None:
    actions = window.chrome.theme_menu.actions()
    assert len(actions) == 4
    assert [action.data() for action in actions] == ["system", "default", "dark", "eye-care"]
    assert all(action.isCheckable() for action in actions)
    assert window.chrome.theme_group.isExclusive()


def test_language_menu_has_two_entries(window) -> None:
    actions = window.chrome.language_menu.actions()
    assert [action.data() for action in actions] == ["zh-CN", "en-US"]
    assert window.chrome.language_group.isExclusive()


def test_theme_menu_action_persists_choice(window, ui_settings) -> None:
    window.chrome._theme_actions[ThemeMode.EYE_CARE].trigger()
    assert window.theme_mode() is ThemeMode.EYE_CARE
    assert THEMES["eye-care"].paper.upper() in QApplication.instance().styleSheet()
    assert ui_settings.value(SETTINGS_KEY_THEME) == "eye-care"


def test_margin_visible_at_1440_and_hidden_at_1280(window, qtbot) -> None:
    window.resize(1440, 900)
    qtbot.wait(20)
    assert not window.margin.isHidden()
    assert window.margin.isVisible()

    window.resize(1279, 800)
    qtbot.wait(20)
    assert window.margin.isHidden()

    window.resize(1440, 900)
    qtbot.wait(20)
    assert not window.margin.isHidden()


def test_apply_breakpoint_threshold(window) -> None:
    window.shell.apply_breakpoint(MARGIN_BREAKPOINT)
    assert not window.margin.isHidden()
    window.shell.apply_breakpoint(MARGIN_BREAKPOINT - 1)
    assert window.margin.isHidden()


def test_status_bar_shows_version_theme_language_and_events(window, qtbot) -> None:
    labels = window._status_labels
    assert "0.1.0" in labels["version"].text()
    assert "DEFAULT" in labels["theme"].text().upper()
    assert "zh-CN" in labels["lang"].text()
    assert labels["events"].text().endswith("0")

    window.bus.publish(LocaleChanged(locale="en-US"))
    window.bus.publish(LocaleChanged(locale="en-US"))
    qtbot.waitUntil(lambda: window.event_count == 2, timeout=3000)
    assert window._status_labels["events"].text().endswith("2")


def test_events_from_worker_thread_reach_the_window(window, qtbot) -> None:
    import threading

    def worker() -> None:
        window.bus.publish(LocaleChanged(locale="en-US"))

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=5)

    qtbot.waitUntil(lambda: window.event_count >= 1, timeout=3000)
    assert window.last_event is not None


def test_close_stops_event_pump(qtbot, ui_settings) -> None:
    from bucket_publisher.app import create_window

    win = create_window(language="zh-CN", theme="default", settings=ui_settings)
    qtbot.addWidget(win)
    win.show()
    qtbot.wait(20)
    assert win.pump.is_running()
    win.close()
    assert not win.pump.is_running()


def test_saved_preferences_are_restored_at_startup(qtbot, tmp_path) -> None:
    from PySide6.QtCore import QSettings

    from bucket_publisher.app import create_window

    settings = QSettings(str(tmp_path / "restore.ini"), QSettings.Format.IniFormat)
    settings.setValue(SETTINGS_KEY_THEME, "dark")
    settings.setValue(SETTINGS_KEY_LANGUAGE, "en-US")
    settings.sync()

    win = create_window(settings=settings)
    qtbot.addWidget(win)
    try:
        assert win.theme_mode() is ThemeMode.DARK
        assert win.translator.language() == "en-US"
        assert THEMES["dark"].paper.upper() in QApplication.instance().styleSheet()
    finally:
        win.close()


@pytest.mark.parametrize("lang", ["zh-CN", "en-US"])
def test_no_missing_i18n_keys_after_retranslate(qtbot, ui_settings, lang: str) -> None:
    from bucket_publisher.app import create_window

    win = create_window(theme="dark", settings=ui_settings)
    qtbot.addWidget(win)
    win.show()
    qtbot.wait(20)
    win.translator.clear_missing()
    win.set_language(lang)
    win.set_language("en-US")
    win.set_language("zh-CN")
    assert win.translator.missing_keys() == set(), sorted(win.translator.missing_keys())
    win.close()


# -- shell detail pass: chrome / rail / margin injectors -----------------
def test_chrome_bucket_chip_shows_prefix_and_injected_status(window) -> None:
    chip = window.chrome.bucket_chip
    label = window.translator.tr("chrome.bucket.label", "BUCKET")
    none = window.translator.tr("chrome.bucket.none", "NO PROFILE")
    assert chip.text() == f"{label} · {none}"

    window.chrome.set_bucket("local minio")
    assert chip.text() == f"{label} · local minio"
    # No status injected -> no LED, no fake "connected" copy.
    assert chip.status.isHidden()
    assert chip.dot.isHidden()

    window.chrome.set_bucket_status("未探测")
    assert not chip.status.isHidden()
    assert not chip.dot.isHidden()
    assert chip.status_text == "未探测"
    assert chip.status_tone == "unknown"

    window.chrome.set_bucket_status("READY", tone="ok")
    assert chip.dot.property("state") == "ok"
    assert chip.status.property("state") == "ok"

    window.chrome.set_bucket_status(None)
    assert chip.status.isHidden()
    assert chip.dot.isHidden()

    window.chrome.set_bucket(None)
    assert chip.text() == f"{label} · {none}"


def test_rail_badges_are_optional_and_clearable(window) -> None:
    rail = window.rail
    assert all(item.badge_text == "" and item.badge.isHidden() for item in rail.items())

    assert rail.set_badges({1: "3", "upload": "2"}) == 2
    items = rail.items()
    assert items[1].badge_text == "3"
    assert items[2].badge_text == "2"
    assert not items[1].badge.isHidden()
    assert items[0].badge_text == ""

    rail.clear_badges()
    assert [item.badge_text for item in items] == ["", "", "", "", ""]
    assert all(item.badge.isHidden() for item in items)


def test_rail_pipeline_block_only_shows_injected_counts(window) -> None:
    rail = window.rail
    assert rail.pipeline() == (0, 0, 0)
    assert rail.pipeline_block.isHidden()

    rail.set_pipeline(5, 4, 2)
    assert rail.pipeline() == (5, 4, 2)
    assert not rail.pipeline_block.isHidden()
    assert rail.pending_value.text() == "5"
    assert rail.queued_value.text() == "4"
    assert rail.failed_value.text() == "2"
    assert rail.failed_value.property("tone") == "warn"

    rail.set_pipeline(0, 0, 0)
    assert rail.pipeline_block.isHidden()
    assert rail.failed_value.property("tone") == "normal"


def test_margin_workspace_and_cache_injectors(window) -> None:
    margin = window.margin
    assert margin.workspace_path is None
    assert margin._workspace_block.isHidden()
    assert margin.cache_state is None
    empty_copy = margin._cache_block.body.text()

    margin.set_workspace(r"C:\data\publisher\workspace.sqlite")
    assert margin.workspace_path == r"C:\data\publisher\workspace.sqlite"
    assert not margin._workspace_block.isHidden()
    workspace_body = margin._workspace_block.body.text()
    assert "sqlite" in workspace_body
    assert margin._workspace_block.body.toolTip() == margin.workspace_path

    margin.set_workspace(None)
    assert margin.workspace_path is None
    assert margin._workspace_block.isHidden()

    margin.set_cache_state("HEAD ×2 · 4 min")
    assert margin._cache_block.body.text() == "HEAD ×2 · 4 min"
    assert margin._cache_block.body.property("injected") is True

    margin.set_cache_state(None)
    assert margin.cache_state is None
    assert margin._cache_block.body.text() == empty_copy
    assert margin._cache_block.body.property("injected") is False


def test_retranslate_is_text_only_and_keeps_shell_injections(window) -> None:
    from PySide6.QtWidgets import QWidget

    window.chrome.set_bucket("mirror")
    window.chrome.set_bucket_status("READY", tone="ok")
    window.rail.set_pipeline(1, 2, 3)
    window.rail.set_badges({0: "9"})

    before = len(window.shell.findChildren(QWidget))
    window.set_language("en-US")
    window.set_language("zh-CN")

    assert len(window.shell.findChildren(QWidget)) == before
    assert window.chrome.bucket_chip.status.text() == "READY"
    assert window.rail.pipeline() == (1, 2, 3)
    assert window.rail.items()[0].badge_text == "9"
    assert window.chrome.brand.text() == window.translator.tr("chrome.brand", "BUCKET SYNC")


def test_shell_fragment_is_scoped_and_resolvable(repo_root) -> None:
    import re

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
        / "shell.qss.tmpl"
    )
    text = fragment.read_text(encoding="utf-8")
    assert unresolved_placeholders(text) == []
    assert "border-radius" not in text
    assert "box-shadow" not in text

    body = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    # Protect ``${fs_*}/$token`` placeholders: their braces are not rule blocks.
    body = re.sub(r"\$\{?[A-Za-z0-9_]+\}?", "TOKEN", body)
    selectors = [group.strip() for group in re.findall(r"([^{}]+)\{", body)]
    assert selectors
    for selector_list in selectors:
        for selector in selector_list.split(","):
            selector = selector.strip()
            assert any(
                family in selector for family in ("#chrome", "#rail", "#margin")
            ), selector
    # The loader really concatenates the fragment after the base template.
    assert "chromeBucketChipDot" in load_stylesheet_text()
