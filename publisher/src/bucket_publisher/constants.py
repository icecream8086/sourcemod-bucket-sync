"""Process-wide constants that are not language- or theme-dependent.

Only plain literals live here so that every layer can import it without
creating a cycle (domain/ports are allowed to import the standard library only;
they may still import this module's values, see ARCHITECTURE section 3).
"""

from __future__ import annotations

APP_NAME = "Bucket Sync Publisher"
APP_ID = "Publisher"
ORG_NAME = "BucketSync"

APP_VERSION = "0.1.0"
BUILD_STAGE = "M1"
VERSION_LABEL = f"{APP_VERSION}-{BUILD_STAGE}"

# Workspace catalog version (PRAGMA user_version) and the only file names that
# may live beside it (ARCHITECTURE section 7).
SCHEMA_VERSION = 1
PLUGIN_API_VERSION = 1

DEFAULT_LANGUAGE = "zh-CN"
FALLBACK_LANGUAGE = "zh-CN"
SUPPORTED_LANGUAGES: tuple[str, ...] = ("zh-CN", "en-US")

DEFAULT_THEME = "eye-care"

WINDOW_DEFAULT_WIDTH = 1440
WINDOW_DEFAULT_HEIGHT = 900
WINDOW_MIN_WIDTH = 1280
WINDOW_MIN_HEIGHT = 800

CHROME_HEIGHT = 64
RAIL_WIDTH = 244
RAIL_ITEM_HEIGHT = 66
MARGIN_WIDTH = 300
MARGIN_BREAKPOINT = 1400
STATUS_HEIGHT = 30

EVENT_PUMP_INTERVAL_MS = 50
EVENT_PUMP_BATCH = 64

SETTINGS_KEY_THEME = "theme/mode"
SETTINGS_KEY_LANGUAGE = "i18n/language"
SETTINGS_KEY_FONT_SCALE = "ui/font_scale"

# QSettings identifiers (also used by app.py for QApplication metadata).
QT_SETTINGS_ORG = ORG_NAME
QT_SETTINGS_APP = APP_ID
