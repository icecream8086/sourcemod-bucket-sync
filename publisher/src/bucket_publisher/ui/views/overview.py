"""``OverviewView``: the field-sheet dashboard (UI-LAYER sections 2/7/8).

The page keeps ``PageBase``'s fixed sheet head and replaces the page body
body with a real dashboard:

* an **active bucket hero** (name, endpoint / bucket / region / path-style
  cells, an ACTIVE/NO PROFILE state pill and a refresh control);
* a **KPI row** -- pending (draft + failed), uploaded, S3 capability and the
  object cache.  The two system gauges read *persisted* rows only (the last
  probe snapshot and the ``objects`` cache), so the S3 tile shows
  ``S3 · OK`` / ``S3 · DEGRADED`` with the probe age, and the cache tile shows
  the cached-object count with the newest ``last_seen``: never a live probe, a
  fabricated "connected" or an invented hit rate.  With no capability row the
  S3 tile stays ``NOT PROBED``; with an empty cache the count stays ``—``;
* four **stat tiles** -- draft / uploaded / failed / disabled -- with the
  orange (signal) and lime accents reserved for the statuses that matter;
* a **quick actions** strip that only *emits intent* (``addEntryRequested``,
  ``uploadRequested``, ``bucketsRequested``, ``exportRequested``); the view
  never calls a service;
* a **sources** strip: local files is the only live provider, the other three
  are disabled "coming soon" placeholders that cannot be clicked;
* a **recent entries** ledger plus a compact **queue snapshot** panel (ledger
  counts only, no fabricated jobs or percentages) with an OPEN UPLOAD link
  that emits the existing ``uploadRequested`` signal;
* an honest empty state when there is no active bucket profile.

Rendering only: data arrives through
``OverviewController.snapshotReady(OverviewSnapshot)``; errors arrive as
``errorOccurred(tuple[ValidationIssue, ...])`` and are rendered with
``ui.models.issues``.  ``retranslate`` swaps text in place and never rebuilds a
widget, so the scroll position and focus survive a language switch.
"""

from __future__ import annotations

from datetime import datetime, timezone

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...domain.models import BucketProfile, EntryStatus, MapEntry, ValidationIssue
from ..controllers.overview_controller import (
    PROBE_STALE_SECONDS,
    OverviewSnapshot,
)
from ..i18n.translator import Translator
from ..models.issues import EM_DASH, issues_text
from ..components import Banner, StatTile, StatusPill, repolish as _repolish, StatTile, StatusPill
from .base import PageBase

_STATUS_ORDER: tuple[EntryStatus, ...] = (
    EntryStatus.DRAFT,
    EntryStatus.UPLOADED,
    EntryStatus.FAILED,
    EntryStatus.DISABLED,
)

_STATUS_DEFAULTS = {
    EntryStatus.DRAFT: "DRAFT",
    EntryStatus.UPLOADED: "UPLOADED",
    EntryStatus.FAILED: "FAILED",
    EntryStatus.DISABLED: "DISABLED",
}

#: (snapshot attribute, label key, English default) for the hero cells.
_HERO_CELLS: tuple[tuple[str, str, str], ...] = (
    ("endpoint", "profiles.th.endpoint", "ENDPOINT"),
    ("bucket", "profiles.th.bucket", "BUCKET"),
    ("region", "profiles.th.region", "REGION"),
    ("path_style", "profile.field.path_style", "path-style"),
)

#: Instrument code stamps for the KPI row (hero keeps ``B-01``).
_KPI_CODES = {
    "pending": "P-02",
    "uploaded": "U-03",
    "s3": "L-04",
    "cache": "C-05",
}

#: Publishing sources: only ``live`` is available today; the rest are
#: placeholders that are rendered disabled and never emit a signal.
#: ``(id, name key, name default, note key, note default, state)``
_SOURCES: tuple[tuple[str, str, str, str, str, str], ...] = (
    (
        "local",
        "overview.sources.local",
        "LOCAL FILES",
        "overview.sources.local.note",
        "Entries, import and manual keys.",
        "live",
    ),
    (
        "folder",
        "overview.sources.folder",
        "FOLDER",
        "overview.sources.folder.note",
        "Batch scan of a directory.",
        "soon",
    ),
    (
        "tar",
        "overview.sources.tar",
        "TAR.ZST",
        "overview.sources.tar.note",
        "Stream an addon archive.",
        "soon",
    ),
    (
        "workshop",
        "overview.sources.workshop",
        "STEAM WORKSHOP",
        "overview.sources.workshop.note",
        "Subscribe and mirror a collection.",
        "soon",
    ),
)




def _status_text(translator: Translator, status: EntryStatus) -> str:
    """Localized status word (falls back to the English stamp)."""
    return translator.tr(
        f"entries.status.{status.value}", _STATUS_DEFAULTS[status]
    )


def _format_age(translator: Translator, seconds: int | None) -> str:
    """Relative mono stamp for a measured age (``5 MIN AGO``); ``—`` if unknown.

    Older than two days switches to whole days; a very old stamp simply reads
    ``N D AGO`` -- no month math and no timezone-dependent absolute string.
    """
    if seconds is None:
        return EM_DASH
    seconds = max(0, int(seconds))
    if seconds < 60:
        return translator.tr("overview.age.just_now", "JUST NOW")
    minutes = seconds // 60
    if minutes < 60:
        return translator.tr("overview.age.minutes", "{count} MIN AGO", count=minutes)
    hours = minutes // 60
    if hours < 48:
        return translator.tr("overview.age.hours", "{count} H AGO", count=hours)
    return translator.tr(
        "overview.age.days", "{count} D AGO", count=hours // 24
    )


class _SectionHead(QWidget):
    """Title + hard rule + mono meta stamp, like the prototype's section head."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("overviewSection")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        self.title_label = QLabel(self)
        self.title_label.setObjectName("overviewSectionTitle")
        self.rule = QFrame(self)
        self.rule.setObjectName("overviewSectionRule")
        self.rule.setFixedHeight(1)
        self.rule.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.meta_label = QLabel(self)
        self.meta_label.setObjectName("overviewSectionMeta")

        row.addWidget(self.title_label, 0)
        row.addWidget(self.rule, 1)
        row.addWidget(self.meta_label, 0)


class _QuickActionButton(QPushButton):
    """A bordered quick-action card: number, title, one-line description, arrow."""

    def __init__(self, number: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("overviewQuickButton")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumHeight(96)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(3)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.number_label = QLabel(number, self)
        self.number_label.setObjectName("overviewQuickNo")
        self.arrow_label = QLabel("\u2192", self)
        self.arrow_label.setObjectName("overviewQuickArrow")
        self.arrow_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        top.addWidget(self.number_label, 0)
        top.addStretch(1)
        top.addWidget(self.arrow_label, 0)

        self.title_label = QLabel(self)
        self.title_label.setObjectName("overviewQuickTitle")
        self.desc_label = QLabel(self)
        self.desc_label.setObjectName("overviewQuickDesc")
        self.desc_label.setWordWrap(True)
        self.desc_label.setMinimumWidth(0)
        self.desc_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )

        layout.addLayout(top)
        layout.addWidget(self.title_label)
        layout.addWidget(self.desc_label)
        layout.addStretch(1)

        for child in (
            self.number_label,
            self.arrow_label,
            self.title_label,
            self.desc_label,
        ):
            # Clicks and the hover state belong to the button, not to a label.
            child.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
            )
            child.setMinimumWidth(0)

    def set_texts(self, title: str, description: str) -> None:
        self.title_label.setText(title)
        self.desc_label.setText(description)
        accessible = f"{title} \u2014 {description}" if description else title
        self.setAccessibleName(accessible)
        self.setToolTip(description)


class _RecentRow(QFrame):
    """One mono ledger row: index, key, dest, status pill."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("overviewRecentRow")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMinimumHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self._key = ""
        self._dest = ""
        self._status: EntryStatus | None = None

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        self.index_label = QLabel(self)
        self.index_label.setObjectName("overviewRecentIndex")
        self.index_label.setFixedWidth(26)
        self.key_label = QLabel(self)
        self.key_label.setObjectName("overviewRecentKey")
        self.key_label.setMinimumWidth(0)
        self.key_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.dest_label = QLabel(self)
        self.dest_label.setObjectName("overviewRecentDest")
        self.dest_label.setMinimumWidth(0)
        self.dest_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.pill = StatusPill("", state="draft", parent=self)
        self.pill.setFixedWidth(84)
        self.pill.setVisible(False)

        row.addWidget(self.index_label, 0)
        row.addWidget(self.key_label, 3)
        row.addWidget(self.dest_label, 3)
        row.addWidget(self.pill, 0, Qt.AlignmentFlag.AlignVCenter)

    # -- data ------------------------------------------------------------
    @property
    def entry_key(self) -> str:
        """Full key (the label may be visually elided)."""
        return self._key

    def set_entry(
        self, position: int, entry: MapEntry, translator: Translator
    ) -> None:
        self.index_label.setText(f"{position:02d}")
        self._key = entry.key
        self._dest = entry.dest or ""
        self._status = EntryStatus(entry.status)
        self.pill.setVisible(True)
        self.retranslate(translator)
        self._elide()
        self.setToolTip(
            f"{entry.key}\n{entry.dest or EM_DASH}"
        )

    def clear_entry(self) -> None:
        self._key = ""
        self._dest = ""
        self._status = None
        self.index_label.setText("")
        self.key_label.setText("")
        self.dest_label.setText("")
        self.pill.clear()
        self.pill.setVisible(False)
        self.setToolTip("")

    def retranslate(self, translator: Translator) -> None:
        if self._status is not None:
            self.pill.set_state(
                self._status.value, _status_text(translator, self._status)
            )

    # -- painting --------------------------------------------------------
    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt entry point
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        for label, text in (
            (self.key_label, self._key),
            (self.dest_label, self._dest),
        ):
            width = label.width()
            if width <= 0:
                label.setText(text)
                continue
            label.setText(
                label.fontMetrics().elidedText(
                    text, Qt.TextElideMode.ElideMiddle, width
                )
            )


class _HeroCell(QFrame):
    """One labelled hero field (ENDPOINT / BUCKET / REGION / path-style)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("overviewHeroCell")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 7, 14, 7)
        layout.setSpacing(2)

        self.label = QLabel(self)
        self.label.setObjectName("overviewHeroCellLabel")
        self.value = QLabel(self)
        self.value.setObjectName("overviewHeroCellValue")
        self.value.setMinimumWidth(0)
        self.value.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        layout.addWidget(self.label)
        layout.addWidget(self.value)

    def set(self, label: str, value: str, tooltip: str = "") -> None:
        self.label.setText(label)
        self.value.setText(value)
        self.value.setToolTip(tooltip or value)


class _KpiTile(QFrame):
    """One compact instrument gauge: code stamp, label, value, mono meta.

    ``tone`` only paints the left accent rule (plain / signal / lime / unknown);
    the tile itself never invents a state -- the caller passes the reading.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("overviewKpiTile")
        self.setProperty("tone", "plain")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(84)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(13, 10, 13, 10)
        layout.setSpacing(3)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.label = QLabel(self)
        self.label.setObjectName("overviewKpiLabel")
        self.label.setMinimumWidth(0)
        self.label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.code_label = QLabel(self)
        self.code_label.setObjectName("overviewKpiCode")
        self.code_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        head.addWidget(self.label, 1)
        head.addWidget(self.code_label, 0)

        self.value = QLabel(self)
        self.value.setObjectName("overviewKpiValue")
        self.meta = QLabel(self)
        self.meta.setObjectName("overviewKpiMeta")
        self.meta.setWordWrap(True)
        self.meta.setMinimumWidth(0)
        self.meta.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )

        layout.addLayout(head)
        layout.addWidget(self.value)
        layout.addWidget(self.meta)
        layout.addStretch(1)

    def set_data(
        self,
        code: str,
        label: str,
        value: str,
        meta: str = "",
        *,
        tone: str = "plain",
    ) -> None:
        self.code_label.setText(code)
        self.label.setText(label)
        self.value.setText(value)
        self.meta.setText(meta)
        self.meta.setVisible(bool(meta))
        description = f"{label} \u2014 {value}"
        if meta:
            description = f"{description} \u2014 {meta}"
        self.setAccessibleName(description)
        self.setToolTip(description)
        if tone != self.property("tone"):
            self.setProperty("tone", tone)
            _repolish(self)


class _SourceTile(QFrame):
    """One publishing source card.

    A plain ``QFrame`` on purpose: the coming-soon providers must not be
    clickable, so nothing here is a button or carries a cursor. ``state`` is
    ``live`` or ``soon`` and drives the chip/disabled styling.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("overviewSourceTile")
        self.setProperty("state", "soon")
        self.setProperty("last", False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(82)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.name_label = QLabel(self)
        self.name_label.setObjectName("overviewSourceName")
        self.name_label.setWordWrap(True)
        self.name_label.setMinimumWidth(0)
        self.name_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.chip = QLabel(self)
        self.chip.setObjectName("overviewSourceChip")
        self.chip.setProperty("state", "soon")
        self.chip.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top.addWidget(self.name_label, 1)
        top.addWidget(self.chip, 0)

        self.note_label = QLabel(self)
        self.note_label.setObjectName("overviewSourceNote")
        self.note_label.setWordWrap(True)
        self.note_label.setMinimumWidth(0)
        self.note_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )

        layout.addLayout(top)
        layout.addWidget(self.note_label)
        layout.addStretch(1)

        for child in (self.name_label, self.chip, self.note_label):
            child.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
            )

    def set_source(
        self, name: str, note: str, chip: str, *, state: str
    ) -> None:
        self.name_label.setText(name)
        self.note_label.setText(note)
        self.chip.setText(chip)
        self.setProperty("state", state)
        self.chip.setProperty("state", state)
        _repolish(self)
        accessible = f"{name} \u2014 {chip}"
        self.setAccessibleName(accessible)
        self.setAccessibleDescription(note)
        self.setToolTip(note)


class OverviewView(PageBase):
    """The Overview dashboard page (renders a snapshot, emits intent only)."""

    page_id = "overview"
    page_index = 0
    title_key = "page.overview.title"
    title_default = "OVERVIEW"
    subtitle_key = "page.overview.subtitle"
    subtitle_default = "Bucket, S3 connection, cache and the next batch at a glance."

    #: Quick-action intent (the lead wires these to the router/dialogs).
    addEntryRequested = Signal()
    uploadRequested = Signal()
    bucketsRequested = Signal()
    exportRequested = Signal()

    def __init__(
        self,
        translator: Translator,
        controller: object | None = None,
        parent: QWidget | None = None,
    ) -> None:
        self._controller: object | None = None
        self._snapshot: OverviewSnapshot | None = None
        self._last_issues: tuple[ValidationIssue, ...] = ()
        self._recent_count = 0
        super().__init__(translator, parent)
        layout = self._content.layout()
        if layout is not None:
            layout.setStretchFactor(self._body, 1)
        if controller is not None:
            self.bind_controller(controller)

    # -- page construction -------------------------------------------------
    def build_body(self, parent: QWidget) -> QWidget:  # noqa: D401
        """The real dashboard body (overrides the page body card)."""
        body = QFrame(parent)
        self._body = body
        body.setObjectName("overviewBody")
        body.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        body.setMinimumSize(0, 0)

        outer = QVBoxLayout(body)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)

        self.busy = QProgressBar(body)
        self.busy.setObjectName("overviewBusy")
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setFixedHeight(3)
        self.busy.setVisible(False)

        self.banner = Banner(self._translator, tone="error", parent=body)
        self.banner.setVisible(False)

        outer.addWidget(self.busy)
        outer.addWidget(self.banner)
        outer.addWidget(self._build_hero(body))
        outer.addWidget(self._build_kpis(body))
        self.status_head = _SectionHead(body)
        outer.addWidget(self.status_head)
        outer.addWidget(self._build_stats(body))
        self.quick_head = _SectionHead(body)
        outer.addWidget(self.quick_head)
        outer.addWidget(self._build_quick_strip(body))
        self.sources_head = _SectionHead(body)
        outer.addWidget(self.sources_head)
        outer.addWidget(self._build_sources(body))
        self.sources_note = QLabel(body)
        self.sources_note.setObjectName("overviewSourcesNote")
        self.sources_note.setWordWrap(True)
        self.sources_note.setMinimumWidth(0)
        outer.addWidget(self.sources_note)
        self.split = self._build_split(body)
        outer.addWidget(self.split)

        self.foot = QLabel(body)
        self.foot.setObjectName("overviewFoot")
        self.foot.setWordWrap(True)
        self.foot.setMinimumWidth(0)
        outer.addWidget(self.foot)
        outer.addStretch(1)

        self.apply_snapshot(None)
        return body

    def _build_hero(self, parent: QWidget) -> QWidget:
        hero = QFrame(parent)
        self.hero = hero
        hero.setObjectName("overviewHero")
        hero.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        layout = QVBoxLayout(hero)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.hero_kicker = QLabel(hero)
        self.hero_kicker.setObjectName("overviewHeroKicker")
        self.hero_code = QLabel("B-01", hero)
        self.hero_code.setObjectName("overviewHeroCode")
        self.hero_state = StatusPill("", state="empty", parent=hero)
        self.hero_state.setObjectName("overviewHeroState")
        self.hero_cta = QPushButton(hero)
        self.hero_cta.setObjectName("overviewHeroCta")
        self.hero_cta.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hero_cta.clicked.connect(
            lambda _checked=False: self.bucketsRequested.emit()
        )
        self.refresh_button = QPushButton(hero)
        self.refresh_button.setObjectName("overviewRefreshButton")
        self.refresh_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.refresh_button.clicked.connect(lambda _checked=False: self.refresh())

        top.addWidget(self.hero_kicker, 0)
        top.addWidget(self.hero_code, 0)
        top.addStretch(1)
        top.addWidget(self.hero_state, 0)
        top.addWidget(self.hero_cta, 0)
        top.addWidget(self.refresh_button, 0)

        self.hero_name = QLabel(hero)
        self.hero_name.setObjectName("overviewHeroName")
        self.hero_name.setMinimumWidth(0)
        self.hero_name.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.hero_note = QLabel(hero)
        self.hero_note.setObjectName("overviewHeroNote")
        self.hero_note.setWordWrap(True)
        self.hero_note.setMinimumWidth(0)
        self.hero_note.setVisible(False)

        cells = QFrame(hero)
        cells.setObjectName("overviewHeroCells")
        cells_row = QHBoxLayout(cells)
        cells_row.setContentsMargins(0, 0, 0, 0)
        cells_row.setSpacing(0)

        self._hero_cells: dict[str, _HeroCell] = {}
        for position, (attribute, _key, _default) in enumerate(_HERO_CELLS):
            cell = _HeroCell(cells)
            cell.setProperty("first", position == 0)
            cells_row.addWidget(cell, 1)
            self._hero_cells[attribute] = cell

        layout.addLayout(top)
        layout.addWidget(self.hero_name)
        layout.addWidget(self.hero_note)
        layout.addWidget(cells)
        return hero

    def _build_kpis(self, parent: QWidget) -> QWidget:
        kpis = QWidget(parent)
        self.kpis = kpis
        kpis.setObjectName("overviewKpis")
        row = QHBoxLayout(kpis)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        self._kpi: dict[str, _KpiTile] = {}
        for kind in ("pending", "uploaded", "s3", "cache"):
            tile = _KpiTile(kpis)
            row.addWidget(tile, 1)
            self._kpi[kind] = tile
        return kpis

    def _build_sources(self, parent: QWidget) -> QWidget:
        strip = QFrame(parent)
        self.sources_strip = strip
        strip.setObjectName("overviewSources")
        row = QHBoxLayout(strip)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        self._source_tiles: dict[str, _SourceTile] = {}
        for position, (source_id, *_rest) in enumerate(_SOURCES):
            tile = _SourceTile(strip)
            tile.setProperty("last", position == len(_SOURCES) - 1)
            row.addWidget(tile, 1)
            self._source_tiles[source_id] = tile
        return strip

    def _build_split(self, parent: QWidget) -> QWidget:
        split = QWidget(parent)
        split.setObjectName("overviewSplit")
        row = QHBoxLayout(split)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(18)

        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(0)
        self.recent_head = _SectionHead(split)
        left.addWidget(self.recent_head)
        left.addWidget(self._build_recent_panel(split))

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self.queue_head = _SectionHead(split)
        right.addWidget(self.queue_head)
        right.addWidget(self._build_queue_panel(split))
        right.addStretch(1)

        row.addLayout(left, 3)
        row.addLayout(right, 2)
        return split

    def _build_queue_panel(self, parent: QWidget) -> QWidget:
        panel = QFrame(parent)
        self.queue_panel = panel
        panel.setObjectName("overviewQueuePanel")
        panel.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.queue_labels: dict[str, QLabel] = {}
        self.queue_values: dict[str, QLabel] = {}
        for kind in ("pending", "failed"):
            row_frame = QFrame(panel)
            row_frame.setObjectName("overviewQueueRow")
            row_layout = QHBoxLayout(row_frame)
            row_layout.setContentsMargins(0, 7, 0, 7)
            row_layout.setSpacing(10)
            label = QLabel(row_frame)
            label.setObjectName("overviewQueueLabel")
            value = QLabel(row_frame)
            value.setObjectName("overviewQueueValue")
            value.setProperty("tone", "plain")
            value.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            row_layout.addWidget(label, 1)
            row_layout.addWidget(value, 0)
            layout.addWidget(row_frame)
            self.queue_labels[kind] = label
            self.queue_values[kind] = value

        self.queue_note = QLabel(panel)
        self.queue_note.setObjectName("overviewQueueNote")
        self.queue_note.setWordWrap(True)
        self.queue_note.setMinimumWidth(0)
        self.queue_note.setContentsMargins(0, 9, 0, 9)
        layout.addWidget(self.queue_note)

        self.queue_open = QPushButton(panel)
        self.queue_open.setObjectName("overviewQueueOpen")
        self.queue_open.setCursor(Qt.CursorShape.PointingHandCursor)
        self.queue_open.clicked.connect(
            lambda _checked=False: self.uploadRequested.emit()
        )
        layout.addWidget(self.queue_open)
        return panel

    def _build_stats(self, parent: QWidget) -> QWidget:
        stats = QWidget(parent)
        self.stats = stats
        stats.setObjectName("overviewStats")
        row = QHBoxLayout(stats)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        self._tiles: dict[EntryStatus, StatTile] = {}
        for status in _STATUS_ORDER:
            tile = StatTile(self._translator, parent=stats)
            tile.setMinimumHeight(88)
            row.addWidget(tile, 1)
            self._tiles[status] = tile
        return stats

    def _build_quick_strip(self, parent: QWidget) -> QWidget:
        strip = QWidget(parent)
        self.quick_strip = strip
        strip.setObjectName("overviewQuickStrip")
        row = QHBoxLayout(strip)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)

        self._quick: dict[str, _QuickActionButton] = {}
        signals = {
            "add": self.addEntryRequested,
            "upload": self.uploadRequested,
            "buckets": self.bucketsRequested,
            "export": self.exportRequested,
        }
        for position, (kind, signal) in enumerate(signals.items(), start=1):
            button = _QuickActionButton(f"{position:02d}", strip)
            button.clicked.connect(
                lambda _checked=False, sig=signal: sig.emit()
            )
            row.addWidget(button, 1)
            self._quick[kind] = button
        return strip

    def _build_recent_panel(self, parent: QWidget) -> QWidget:
        panel = QFrame(parent)
        self.recent_panel = panel
        panel.setObjectName("overviewRecentPanel")
        panel.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        head = QFrame(panel)
        head.setObjectName("overviewRecentHead")
        head_row = QHBoxLayout(head)
        head_row.setContentsMargins(0, 6, 0, 6)
        head_row.setSpacing(10)
        self._recent_head_labels = {
            "index": QLabel("#", head),
            "key": QLabel("", head),
            "dest": QLabel("", head),
            "status": QLabel("", head),
        }
        for name, label in self._recent_head_labels.items():
            label.setObjectName("overviewRecentHeadLabel")
            if name == "index":
                label.setFixedWidth(26)
            if name == "status":
                label.setFixedWidth(84)
                label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head_row.addWidget(self._recent_head_labels["index"], 0)
        head_row.addWidget(self._recent_head_labels["key"], 3)
        head_row.addWidget(self._recent_head_labels["dest"], 3)
        head_row.addWidget(self._recent_head_labels["status"], 0)
        layout.addWidget(head)

        self.recent_rows: list[_RecentRow] = []
        for _ in range(5):
            row = _RecentRow(panel)
            row.setVisible(False)
            layout.addWidget(row)
            self.recent_rows.append(row)

        self.recent_empty = QWidget(panel)
        empty_layout = QVBoxLayout(self.recent_empty)
        empty_layout.setContentsMargins(0, 12, 0, 12)
        empty_layout.setSpacing(4)
        self.recent_empty_title = QLabel(self.recent_empty)
        self.recent_empty_title.setObjectName("overviewRecentEmptyTitle")
        self.recent_empty_body = QLabel(self.recent_empty)
        self.recent_empty_body.setObjectName("overviewRecentEmptyBody")
        self.recent_empty_body.setWordWrap(True)
        self.recent_empty_body.setMinimumWidth(0)
        empty_layout.addWidget(self.recent_empty_title)
        empty_layout.addWidget(self.recent_empty_body)
        self.recent_empty.setVisible(False)
        layout.addWidget(self.recent_empty)
        return panel

    # -- controller wiring -------------------------------------------------
    def bind_controller(self, controller: object) -> None:
        """Attach (or replace) the controller whose snapshot this page renders."""
        self._controller = controller
        controller.snapshotReady.connect(self.apply_snapshot)  # type: ignore[attr-defined]
        controller.errorOccurred.connect(self.show_issues)  # type: ignore[attr-defined]
        controller.busyChanged.connect(self.set_busy)  # type: ignore[attr-defined]

    @property
    def controller(self) -> object | None:
        return self._controller

    # -- data in -----------------------------------------------------------
    def apply_snapshot(self, snapshot: OverviewSnapshot | None) -> None:
        """Render one dashboard snapshot (``None`` = not loaded / no profile)."""
        self._snapshot = snapshot
        profile = None if snapshot is None else snapshot.profile
        has_profile = profile is not None and profile.id is not None

        self.hero.setVisible(True)
        self.kpis.setVisible(has_profile)
        self.status_head.setVisible(has_profile)
        self.stats.setVisible(has_profile)
        self.quick_head.setVisible(has_profile)
        self.quick_strip.setVisible(has_profile)
        self.sources_head.setVisible(has_profile)
        self.sources_strip.setVisible(has_profile)
        self.sources_note.setVisible(has_profile)
        self.split.setVisible(has_profile)
        self.recent_head.setVisible(has_profile)
        self.recent_panel.setVisible(has_profile)
        self.queue_head.setVisible(has_profile)
        self.queue_panel.setVisible(has_profile)

        self._apply_hero(profile)
        if snapshot is not None and has_profile:
            self._apply_stats(snapshot)
            self._apply_kpis(snapshot)
            self._apply_queue(snapshot)
            self._apply_recent(snapshot)
        else:
            self._reset_dashboard()
        self._apply_section_meta()

    def show_issues(self, issues: object) -> None:
        """Render ``tuple[ValidationIssue, ...]`` in the error banner."""
        self._last_issues = tuple(issues or ())  # type: ignore[arg-type]
        if not self._last_issues:
            self.banner.set_text("")
            self.banner.setVisible(False)
            return
        self.banner.set_text(issues_text(self._translator, self._last_issues))
        self.banner.setVisible(True)

    def set_busy(self, busy: bool) -> None:
        self.busy.setVisible(bool(busy))
        self.refresh_button.setEnabled(not busy)

    # -- refresh / navigation ---------------------------------------------
    def refresh(self) -> None:
        """Ask the controller for a fresh snapshot (no-op without one)."""
        if self._controller is not None:
            self._controller.refresh()  # type: ignore[attr-defined]

    def on_enter(self) -> None:
        """Router hook: the dashboard is cheap, so refresh on every visit."""
        self.refresh()

    # -- snapshot rendering ------------------------------------------------
    def _apply_hero(self, profile: BucketProfile | None) -> None:
        active = profile is not None and profile.id is not None
        self.hero_cta.setVisible(not active)
        self.hero_note.setVisible(not active)
        if not active:
            self.hero_name.setText(
                self._translator.tr("overview.empty.title", "NO ACTIVE BUCKET")
            )
            self.hero_note.setText(
                self._translator.tr(
                    "profiles.empty",
                    "No bucket profile yet: add one to publish anything.",
                )
            )
            values = {
                "endpoint": EM_DASH,
                "bucket": EM_DASH,
                "region": EM_DASH,
                "path_style": EM_DASH,
            }
        else:
            self.hero_name.setText(profile.name or EM_DASH)
            values = {
                "endpoint": profile.endpoint or EM_DASH,
                "bucket": profile.bucket or EM_DASH,
                "region": profile.region or EM_DASH,
                "path_style": "PATH" if profile.path_style else "VHOST",
            }
        for attribute, _key, _default in _HERO_CELLS:
            self._hero_cells[attribute].set(
                self._default_cell_label(attribute), values[attribute]
            )
        self._apply_hero_state()

    def _default_cell_label(self, attribute: str) -> str:
        for name, key, default in _HERO_CELLS:
            if name == attribute:
                return self._translator.tr(key, default)
        return attribute  # pragma: no cover - defensive

    def _apply_hero_state(self) -> None:
        profile = None if self._snapshot is None else self._snapshot.profile
        active = profile is not None and profile.id is not None
        if active:
            self.hero_state.set_state(
                "active", self._translator.tr("overview.hero.active", "ACTIVE")
            )
        else:
            self.hero_state.set_state(
                "empty", self._translator.tr("overview.hero.empty", "NO PROFILE")
            )

    def _apply_stats(self, snapshot: OverviewSnapshot) -> None:
        total = int(snapshot.total_entries)
        for status in _STATUS_ORDER:
            count = snapshot.count(status)
            tile = self._tiles[status]
            tile.set_data(
                _status_text(self._translator, status),
                str(count),
                f"{count} / {total}" if total else f"{count} / 0",
            )
            if status is EntryStatus.UPLOADED:
                tile.set_tone("lime" if count else "plain")
            elif status is EntryStatus.FAILED:
                tile.set_tone("signal" if count else "plain")
            else:
                tile.set_tone("plain")

    def _apply_kpis(self, snapshot: OverviewSnapshot) -> None:
        """Render the four KPI gauges from measured, persisted readings.

        Only the two ledger gauges carry counts derived from the snapshot; the
        S3 and cache tiles read the persisted probe/cache rows.  A missing
        capability row is still shown as not probed and an empty cache as ``—``
        -- neither tile invents a "connected" state or a hit rate.
        """
        tr = self._translator.tr
        total = int(snapshot.total_entries)
        now = snapshot.read_at or datetime.now(timezone.utc)
        self._kpi["pending"].set_data(
            _KPI_CODES["pending"],
            tr("overview.kpi.pending", "PENDING"),
            str(snapshot.pending),
            tr(
                "overview.kpi.pending.meta",
                "{draft} DRAFT \u00b7 {failed} FAILED",
                draft=snapshot.draft,
                failed=snapshot.failed,
            ),
            tone="signal" if snapshot.pending else "plain",
        )
        self._kpi["uploaded"].set_data(
            _KPI_CODES["uploaded"],
            tr("entries.status.uploaded", "UPLOADED"),
            str(snapshot.uploaded),
            tr(
                "overview.kpi.uploaded.meta",
                "{uploaded} / {total} IN LEDGER",
                uploaded=snapshot.uploaded,
                total=total,
            ),
            tone="lime" if snapshot.uploaded else "plain",
        )
        self._apply_s3_kpi(snapshot, now)
        self._apply_cache_kpi(snapshot, now)

    def _apply_s3_kpi(self, snapshot: OverviewSnapshot, now: datetime) -> None:
        """S3 tile: last probe snapshot, or ``NOT PROBED`` when no row exists."""
        tr = self._translator.tr
        capability = snapshot.capability
        if capability is None:
            self._kpi["s3"].set_data(
                _KPI_CODES["s3"],
                tr("overview.kpi.s3", "S3 CONNECTION"),
                tr("overview.kpi.s3.value", "NOT PROBED"),
                tr(
                    "overview.kpi.s3.meta",
                    "No probe snapshot for this profile yet.",
                ),
                tone="unknown",
            )
            return
        age_seconds = snapshot.probe_age_seconds(now)
        age = _format_age(self._translator, age_seconds)
        codes = ", ".join(snapshot.degraded_codes)
        if snapshot.s3_degraded:
            value = tr("overview.kpi.s3.value.degraded", "S3 \u00b7 DEGRADED")
            if codes:
                meta = tr(
                    "overview.kpi.s3.meta.degraded",
                    "{codes} \u00b7 PROBED {age}",
                    codes=codes,
                    age=age,
                )
            else:
                meta = tr(
                    "overview.kpi.s3.meta.standard",
                    "NOT S3-STANDARD \u00b7 PROBED {age}",
                    age=age,
                )
            tone = "signal"
        else:
            value = tr("overview.kpi.s3.value.ok", "S3 \u00b7 OK")
            meta = tr(
                "overview.kpi.s3.meta.probed", "PROBED {age}", age=age
            )
            tone = "lime"
        if age_seconds is not None and age_seconds > PROBE_STALE_SECONDS:
            meta = f"{meta} \u00b7 {tr('overview.kpi.s3.stale', 'STALE')}"
        self._kpi["s3"].set_data(
            _KPI_CODES["s3"],
            tr("overview.kpi.s3", "S3 CONNECTION"),
            value,
            meta,
            tone=tone,
        )

    def _apply_cache_kpi(self, snapshot: OverviewSnapshot, now: datetime) -> None:
        """Object-cache tile: cached-object count + newest ``last_seen``."""
        tr = self._translator.tr
        count = int(snapshot.object_count)
        if count <= 0:
            self._kpi["cache"].set_data(
                _KPI_CODES["cache"],
                tr("overview.kpi.cache", "CATALOG CACHE"),
                EM_DASH,
                tr(
                    "overview.kpi.cache.meta",
                    "No catalog cache refresh yet.",
                ),
                tone="unknown",
            )
            return
        age = _format_age(self._translator, snapshot.object_age_seconds(now))
        self._kpi["cache"].set_data(
            _KPI_CODES["cache"],
            tr("overview.kpi.cache", "CATALOG CACHE"),
            str(count),
            tr(
                "overview.kpi.cache.meta.seen",
                "LAST SEEN {age}",
                age=age,
            ),
            tone="plain",
        )

    def _apply_queue(self, snapshot: OverviewSnapshot) -> None:
        """Ledger-only queue snapshot: pending/failed counts, no fake progress."""
        tr = self._translator.tr
        readings = (("pending", snapshot.pending), ("failed", snapshot.failed))
        for kind, count in readings:
            self.queue_values[kind].setText(str(count))
            self._set_queue_tone(kind, "signal" if count else "plain")
        self.queue_note.setText(
            tr(
                "overview.queue.note",
                "Ledger counts only: no live job stream is wired in this build.",
            )
        )
        self.queue_open.setText(tr("overview.queue.open", "OPEN UPLOAD \u2192"))
        self.queue_open.setAccessibleName(self.queue_open.text())

    def _set_queue_tone(self, kind: str, tone: str) -> None:
        value = self.queue_values[kind]
        if tone == value.property("tone"):
            return
        value.setProperty("tone", tone)
        _repolish(value)

    def _apply_recent(self, snapshot: OverviewSnapshot) -> None:
        rows = tuple(snapshot.recent[: len(self.recent_rows)])
        for position, row in enumerate(self.recent_rows):
            if position < len(rows):
                row.set_entry(position + 1, rows[position], self._translator)
                row.setVisible(True)
            else:
                row.clear_entry()
                row.setVisible(False)
        self._recent_count = len(rows)
        self.recent_empty.setVisible(not rows)
        self.recent_empty_title.setText(
            self._translator.tr("entries.empty.title", "NO ENTRIES YET")
        )
        self.recent_empty_body.setText(
            self._translator.tr(
                "entries.empty.body",
                "Add an entry or import a sync_map.toml; nothing is uploaded here.",
            )
        )

    def _reset_dashboard(self) -> None:
        for status in _STATUS_ORDER:
            tile = self._tiles[status]
            tile.set_data(
                _status_text(self._translator, status), EM_DASH, ""
            )
            tile.set_tone("plain")
        tr = self._translator.tr
        self._kpi["pending"].set_data(
            _KPI_CODES["pending"], tr("overview.kpi.pending", "PENDING"), EM_DASH
        )
        self._kpi["uploaded"].set_data(
            _KPI_CODES["uploaded"],
            tr("entries.status.uploaded", "UPLOADED"),
            EM_DASH,
        )
        self._kpi["s3"].set_data(
            _KPI_CODES["s3"],
            tr("overview.kpi.s3", "S3 CONNECTION"),
            EM_DASH,
        )
        self._kpi["cache"].set_data(
            _KPI_CODES["cache"],
            tr("overview.kpi.cache", "CATALOG CACHE"),
            EM_DASH,
        )
        for kind in ("pending", "failed"):
            self.queue_values[kind].setText(EM_DASH)
            self._set_queue_tone(kind, "plain")
        self.queue_note.setText("")
        for row in self.recent_rows:
            row.clear_entry()
            row.setVisible(False)
        self._recent_count = 0
        self.recent_empty.setVisible(False)

    def _apply_sources(self) -> None:
        """Render the source strip: exactly one live provider, three placeholders."""
        tr = self._translator.tr
        active_chip = tr("overview.sources.active", "ACTIVE")
        soon_chip = tr("overview.sources.soon", "COMING SOON")
        for source in _SOURCES:
            source_id, name_key, name_default, note_key, note_default, state = (
                source
            )
            self._source_tiles[source_id].set_source(
                tr(name_key, name_default),
                tr(note_key, note_default),
                active_chip if state == "live" else soon_chip,
                state=state,
            )

    def _apply_section_meta(self) -> None:
        tr = self._translator.tr
        total = 0
        if (
            self._snapshot is not None
            and self._snapshot.profile is not None
            and self._snapshot.profile.id is not None
        ):
            total = int(self._snapshot.total_entries)
        self.status_head.meta_label.setText(
            tr("overview.status.meta", "{count} ENTRIES", count=total)
        )
        self.sources_head.meta_label.setText(
            tr(
                "overview.sources.meta",
                "{active} ACTIVE \u00b7 {soon} SOON",
                active=1,
                soon=len(_SOURCES) - 1,
            )
        )
        self.queue_head.meta_label.setText(
            tr("overview.queue.meta", "LEDGER ONLY")
        )
        self.quick_head.meta_label.setText(
            tr("overview.section.quick.meta", "{count} ACTIONS", count=4)
        )
        self.recent_head.meta_label.setText(
            tr("overview.recent.meta", "LAST {count}", count=self._recent_count)
        )
        self._apply_sources()

    # -- i18n --------------------------------------------------------------
    def retranslate(self, translator: Translator) -> None:
        """Swap every page string; never recreate a widget."""
        self._translator = translator
        index = f"{self.page_index + 1:02d}"
        self.kicker.setText(
            translator.tr("page.kicker", "SHEET {index} / M0", index=index)
        )
        self.title.setText(translator.tr(self.title_key, self.title_default))
        self.subtitle.setText(
            translator.tr(self.subtitle_key, self.subtitle_default)
        )
        self.setAccessibleName(self.title.text())
        self.setAccessibleDescription(self.subtitle.text())

        if not hasattr(self, "hero_name"):
            return

        self.hero_kicker.setText(
            translator.tr("overview.hero.kicker", "ACTIVE BUCKET")
        )
        self.hero_code.setText("B-01")
        self.refresh_button.setText(
            translator.tr("overview.refresh", "REFRESH")
        )
        self.hero_cta.setText(translator.tr("nav.sources", "BUCKETS"))
        self.hero_cta.setAccessibleName(self.hero_cta.text())
        self.hero.setAccessibleName(self.hero_kicker.text())

        for attribute, key, default in _HERO_CELLS:
            cell = self._hero_cells[attribute]
            cell.label.setText(translator.tr(key, default))
            cell.value.setToolTip(cell.value.text())

        self.quick_head.title_label.setText(
            translator.tr("overview.section.quick", "QUICK ACTIONS")
        )
        quick_texts = {
            "add": (
                translator.tr("entries.action.add", "NEW ENTRY"),
                translator.tr(
                    "overview.quick.add.desc",
                    "Create a manual key / dest row.",
                ),
            ),
            "upload": (
                translator.tr("nav.upload", "UPLOAD"),
                translator.tr(
                    "overview.quick.upload.desc",
                    "Plan and publish the pending batch.",
                ),
            ),
            "buckets": (
                translator.tr("nav.sources", "BUCKETS"),
                translator.tr(
                    "overview.quick.buckets.desc",
                    "Inspect and switch the active profile.",
                ),
            ),
            "export": (
                translator.tr("entries.action.export", "EXPORT\u2026"),
                translator.tr(
                    "overview.quick.export.desc",
                    "Write sync_map.toml through the export gate.",
                ),
            ),
        }
        for kind, (title, description) in quick_texts.items():
            self._quick[kind].set_texts(title, description)

        self.recent_head.title_label.setText(
            translator.tr("overview.section.recent", "RECENT ENTRIES")
        )
        self.status_head.title_label.setText(
            translator.tr("overview.section.status", "ENTRY STATUS")
        )
        self.sources_head.title_label.setText(
            translator.tr("overview.section.sources", "SOURCES")
        )
        self.queue_head.title_label.setText(
            translator.tr("overview.section.queue", "QUEUE SNAPSHOT")
        )
        self.queue_labels["pending"].setText(
            translator.tr("overview.kpi.pending", "PENDING")
        )
        self.queue_labels["failed"].setText(
            translator.tr("entries.status.failed", "FAILED")
        )
        self.sources_note.setText(
            translator.tr(
                "overview.sources.note",
                "Local files is the only live source; the others are "
                "placeholders and create no uploads.",
            )
        )
        self._recent_head_labels["key"].setText(
            translator.tr("entries.th.key", "KEY")
        )
        self._recent_head_labels["dest"].setText(
            translator.tr("entries.th.dest", "DEST")
        )
        self._recent_head_labels["status"].setText(
            translator.tr("entries.th.status", "STATUS")
        )

        self.recent_empty_title.setText(
            translator.tr("entries.empty.title", "NO ENTRIES YET")
        )
        self.recent_empty_body.setText(
            translator.tr(
                "entries.empty.body",
                "Add an entry or import a sync_map.toml; nothing is uploaded here.",
            )
        )
        self.foot.setText(
            translator.tr(
                "overview.foot",
                "SNAPSHOT ONLY \u00b7 NO NETWORK \u00b7 REFRESH ON ENTER",
            )
        )

        # Dynamic text that embeds a translated word or the snapshot itself.
        snapshot = self._snapshot
        has_profile = (
            snapshot is not None
            and snapshot.profile is not None
            and snapshot.profile.id is not None
        )
        self._apply_hero(None if snapshot is None else snapshot.profile)
        if has_profile:
            self._apply_stats(snapshot)  # type: ignore[arg-type]
            self._apply_kpis(snapshot)  # type: ignore[arg-type]
            self._apply_queue(snapshot)  # type: ignore[arg-type]
        else:
            self._reset_dashboard()
        for row in self.recent_rows:
            row.retranslate(translator)
        self._apply_section_meta()
        self.show_issues(self._last_issues)


__all__ = ["OverviewView"]
