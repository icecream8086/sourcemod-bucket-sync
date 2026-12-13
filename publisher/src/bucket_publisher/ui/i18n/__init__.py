"""i18n facade: runtime-switchable, JSON-backed, no ``.qm`` for business text."""

from __future__ import annotations

from .translator import EM_DASH, LanguageInfo, Translator, default_locales_dir

__all__ = ["EM_DASH", "LanguageInfo", "Translator", "default_locales_dir"]
