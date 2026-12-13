"""Translator: pack parity, the fallback chain and hot language switching."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bucket_publisher.constants import SUPPORTED_LANGUAGES
from bucket_publisher.ui.i18n.translator import EM_DASH, Translator

LOCALES = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "bucket_publisher"
    / "resources"
    / "locales"
)


def _raw(code: str) -> dict[str, str]:
    return json.loads((LOCALES / f"{code}.json").read_text(encoding="utf-8"))


def _keys(code: str) -> set[str]:
    return {key for key in _raw(code) if not key.startswith("_meta")}


@pytest.fixture
def zh(qtbot) -> Translator:
    return Translator(LOCALES, language="zh-CN")


@pytest.fixture
def en(qtbot) -> Translator:
    return Translator(LOCALES, language="en-US")


def test_locale_files_exist() -> None:
    for code in SUPPORTED_LANGUAGES:
        assert (LOCALES / f"{code}.json").is_file(), code


def test_key_sets_are_identical() -> None:
    zh_keys, en_keys = _keys("zh-CN"), _keys("en-US")
    assert zh_keys == en_keys, (
        f"missing in en-US: {sorted(zh_keys - en_keys)}; "
        f"missing in zh-CN: {sorted(en_keys - zh_keys)}"
    )
    assert len(zh_keys) >= 45


def test_required_key_groups_are_covered() -> None:
    keys = _keys("zh-CN")
    required = {"app.title", "nav.index", "nav.foot", "nav.overview", "nav.entries",
                "nav.upload", "nav.sources", "nav.settings", "page.kicker",
                "placeholder.title", "placeholder.body", "placeholder.note",
                "chrome.brand", "chrome.brand.sub", "chrome.bucket.none",
                "chrome.theme", "chrome.language",
                "theme.system", "theme.default", "theme.dark", "theme.eye_care",
                "lang.menu.zh", "lang.menu.en",
                "status.m0", "status.version", "status.theme", "status.lang", "status.events",
                "margin.kicker", "margin.plate", "margin.cache", "margin.notes"}
    for page in ("overview", "entries", "upload", "sources", "settings"):
        required.add(f"page.{page}.title")
        required.add(f"page.{page}.subtitle")
    assert required <= keys, sorted(required - keys)


def test_values_are_non_empty() -> None:
    for code in SUPPORTED_LANGUAGES:
        empty = [key for key, value in _raw(code).items() if not value.strip()]
        assert not empty, (code, empty)


def test_resolves_current_language(en: Translator) -> None:
    assert en.tr("nav.entries", "ENTRIES") == "ENTRIES"
    assert en.language() == "en-US"
    assert en.missing_keys() == set()


def test_missing_key_falls_back_to_default(en: Translator) -> None:
    assert en.tr("no.such.key", "Fallback text") == "Fallback text"
    assert "no.such.key" in en.missing_keys()


def test_missing_key_never_returns_key_name(en: Translator) -> None:
    result = en.tr("no.such.key", "")
    assert result == EM_DASH
    assert "no.such.key" not in result


def test_fallback_chain_uses_zh_cn_before_default(tmp_path: Path, qtbot) -> None:
    locales = tmp_path / "locales"
    locales.mkdir()
    (locales / "zh-CN.json").write_text(
        json.dumps({"_meta.locale": "zh-CN", "only.in.zh": "中文兜底"}), encoding="utf-8"
    )
    (locales / "en-US.json").write_text(
        json.dumps({"_meta.locale": "en-US", "other.key": "value"}), encoding="utf-8"
    )
    translator = Translator(locales, language="en-US")
    assert translator.tr("only.in.zh", "default text") == "中文兜底"
    assert "only.in.zh" in translator.missing_keys()
    assert translator.tr("nowhere.key", "default text") == "default text"


def test_parameter_substitution(en: Translator) -> None:
    text = en.tr("page.kicker", "SHEET {index} / M1", index="03")
    assert text == "SHEET 03 / M1"


def test_missing_parameter_is_kept(en: Translator) -> None:
    text = en.tr("page.kicker", "SHEET {index} / M0")
    assert "{index}" in text


def test_language_switch_emits_signal(qtbot, en: Translator) -> None:
    with qtbot.waitSignal(en.languageChanged, timeout=1000) as blocker:
        en.set_language("zh-CN")
    assert blocker.args == ["zh-CN"]
    assert en.language() == "zh-CN"
    assert en.tr("nav.entries", "ENTRIES") not in {"ENTRIES", ""}


def test_switching_to_same_language_is_silent(qtbot, en: Translator) -> None:
    emitted: list[str] = []
    en.languageChanged.connect(emitted.append)
    en.set_language("en-US")
    assert emitted == []


def test_available_languages(qtbot) -> None:
    translator = Translator(LOCALES, language="zh-CN")
    available = translator.available()
    assert [info.code for info in available] == list(SUPPORTED_LANGUAGES)
    assert all(info.display for info in available)


def test_unsupported_language_falls_back(qtbot) -> None:
    translator = Translator(LOCALES, language="de-DE")
    assert translator.language() == "zh-CN"
    translator.set_language("fr-FR")
    assert translator.language() == "zh-CN"


def test_corrupt_pack_does_not_block_startup(tmp_path: Path, qtbot) -> None:
    locales = tmp_path / "locales"
    locales.mkdir()
    (locales / "zh-CN.json").write_text("{not json", encoding="utf-8")
    (locales / "en-US.json").write_text('{"a.key": "A"}', encoding="utf-8")
    translator = Translator(locales, language="en-US")
    assert translator.tr("a.key", "fallback") == "A"
    assert translator.tr("b.key", "fallback") == "fallback"
