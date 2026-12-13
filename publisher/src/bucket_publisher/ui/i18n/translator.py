"""``Translator``: the single entry point for every user-visible string (ADR-015).

Lookup chain: current language -> zh-CN -> caller supplied ``default`` -> "—".
A key name is never returned, even when the whole locale file is missing.

Business strings live in ``resources/locales/<lang>.json`` as a flat map of
dotted keys. Code passes an English ``default`` so a missing key degrades to
English instead of a raw key, and ``missing_keys()`` records the gap for CI.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Callable, NamedTuple

from PySide6.QtCore import QObject, Signal

from ...constants import DEFAULT_LANGUAGE, FALLBACK_LANGUAGE, SUPPORTED_LANGUAGES
from ...foundation.paths import locales_dir as _locales_dir

logger = logging.getLogger(__name__)

EM_DASH = "—"


class LanguageInfo(NamedTuple):
    """One selectable UI language."""

    code: str
    display: str


class _SafeDict(dict):
    """``str.format_map`` helper: an absent parameter keeps its ``{placeholder}``."""

    def __missing__(self, key: str) -> str:  # pragma: no cover - trivial
        return "{" + key + "}"


def default_locales_dir() -> Path:
    """Locales resolved by the shared path layer (source, wheel or _MEIPASS)."""
    return _locales_dir()


class Translator(QObject):
    """Loads JSON locale packs and resolves keys at runtime."""

    languageChanged = Signal(str)

    def __init__(
        self,
        locales_dir: Path | str | None = None,
        language: str = DEFAULT_LANGUAGE,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._dir = Path(locales_dir) if locales_dir is not None else default_locales_dir()
        self._packs: dict[str, dict[str, str]] = {}
        self._plugin_fallbacks: dict[str, Callable[[str], str | None]] = {}
        self._missing: set[str] = set()
        self._language = DEFAULT_LANGUAGE
        self._load_packs()
        self._language = self._normalize(language)

    # -- discovery ---------------------------------------------------------
    def _load_packs(self) -> None:
        for code in SUPPORTED_LANGUAGES:
            path = self._dir / f"{code}.json"
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                logger.error("locale pack missing: %s", path)
                self._packs[code] = {}
                continue
            except (OSError, ValueError):
                # A corrupt pack must not block startup (i18n.feature): fall back to zh-CN.
                logger.exception("locale pack unreadable: %s", path)
                self._packs[code] = {}
                continue
            self._packs[code] = {
                str(key): str(value)
                for key, value in raw.items()
                if not str(key).startswith("_meta") and isinstance(value, str)
            }

    def _normalize(self, language: str | None) -> str:
        if language in self._packs:
            return str(language)
        if language and language not in self._packs:
            logger.warning("unsupported language %r, falling back to %s", language, DEFAULT_LANGUAGE)
        return DEFAULT_LANGUAGE

    # -- public API --------------------------------------------------------
    @property
    def locales_dir(self) -> Path:
        return self._dir

    def language(self) -> str:
        """Current language code (``zh-CN`` or ``en-US``)."""
        return self._language

    def available(self) -> list[LanguageInfo]:
        """Selectable languages, display names read from each pack's ``_meta.display``."""
        result: list[LanguageInfo] = []
        for code in SUPPORTED_LANGUAGES:
            display = code
            try:
                meta = json.loads((self._dir / f"{code}.json").read_text(encoding="utf-8"))
                display = str(meta.get("_meta.display", code))
            except (OSError, ValueError):
                display = code
            result.append(LanguageInfo(code, display))
        return result

    def set_language(self, language: str) -> None:
        """Hot-swap the language; emits ``languageChanged`` once when it really changes."""
        normalized = self._normalize(language)
        if normalized == self._language:
            return
        self._language = normalized
        logger.info("language changed to %s", normalized)
        self.languageChanged.emit(normalized)

    def tr(self, key: str, default: str, /, **params: Any) -> str:
        """Resolve ``key`` never returning the key name itself."""
        text = self._lookup(key, default)
        if params and "{" in text:
            try:
                text = text.format_map(_SafeDict(params))
            except (ValueError, IndexError, KeyError):  # pragma: no cover - defensive
                logger.warning("bad placeholder syntax in locale string %r", key)
        return text

    def _lookup(self, key: str, default: str) -> str:
        current = self._packs.get(self._language, {})
        if key in current:
            return current[key] or EM_DASH
        # Missing in the active pack: record it, warn, then walk the fallback chain.
        self._missing.add(key)
        logger.warning("missing i18n key %r in %s", key, self._language)
        fallback = self._packs.get(FALLBACK_LANGUAGE, {})
        if key in fallback and fallback[key]:
            return fallback[key]
        plugin_text = self._plugin_lookup(key)
        if plugin_text is not None:
            return plugin_text
        return default if default else EM_DASH

    def _plugin_lookup(self, key: str) -> str | None:
        for namespace, resolve in self._plugin_fallbacks.items():
            if key.startswith(namespace):
                try:
                    value = resolve(key)
                except Exception:  # pragma: no cover - plugin isolation
                    logger.exception("plugin locale fallback raised for %r", key)
                    return None
                if value:
                    return value
        return None

    def register_fallback(self, namespace: str, resolve: Callable[[str], str | None]) -> None:
        """Attach a plugin locale pack to the same chain (key space ``plugin.<id>.``)."""
        self._plugin_fallbacks[namespace] = resolve

    def unregister_fallback(self, namespace: str) -> None:
        self._plugin_fallbacks.pop(namespace, None)

    def missing_keys(self) -> set[str]:
        """Keys requested at least once that the current language pack lacks."""
        return set(self._missing)

    def clear_missing(self) -> None:
        self._missing.clear()

    def keys(self, language: str | None = None) -> set[str]:
        """Keys of one pack (defaults to the current language); used by the parity test."""
        return set(self._packs.get(language or self._language, {}))
