"""``SettingsView``: the Settings / Export console (UI-LAYER sections 2/9).

The page is a *read-only sheet* plus the export command surface, laid out like
the prototype's settings sheet (``data-view="settings"``): two hard-ruled
columns of bordered blocks, mono metadata, uppercase stamps and orange/lime
signal accents.

Strict MVC boundary:

* **data in** (the lead connects the controller's signals to these slots)
  ``apply_snapshot`` / ``apply_export_plan`` / ``apply_export_report`` /
  ``show_issues`` / ``set_busy``;
* **commands out** (plain signals, the lead wires them)
  ``reloadRequested`` / ``previewRequested`` / ``exportRequested(str)`` /
  ``clearRequested`` / ``bucketsRequested``;
* the view never calls a service, never imports ``infrastructure`` and never
  rebuilds a widget in ``retranslate`` (text only).

Paths and the appearance codes are injected, because the view may not import
``infrastructure.packaging.paths`` or the theme manager::

    view.set_paths({
        "data_dir": ...,       # publisher/data_dir()
        "workspace_db": ...,   # publisher/workspace_path()
        "log_path": ...,       # publisher/log_path()
        "export_dir": ...,     # ConfigStore export default dir
    })
    view.set_appearance(language="zh-CN", theme="default")
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Mapping

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..controllers.settings_controller import SettingsController
from ..i18n.translator import Translator
from ..components import repolish as _repolish
from ..format import EM_DASH, format_bytes
from ..models.issues import issues_text
from ..theme.tokens import FONT_SCALES
from .base import PageBase

SYNC_MAP_NAME = "sync_map.toml"

#: ``set_paths`` keys the lead must provide (missing/empty keys show an em dash).
PATH_KEYS: tuple[str, ...] = ("data_dir", "workspace_db", "log_path", "export_dir")




class _MetaValue(QLabel):
    """Mono metadata cell that elides in the middle instead of widening the sheet.

    A 64-char SHA-256 or a deep export path is an unbreakable word; a plain
    ``QLabel`` would make the whole settings grid demand that pixel width.  This
    label keeps the full string as its text/tooltip and only *paints* the elided
    form, so the layout minimum stays near zero.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full = ""
        self.setObjectName("settingsExportValue")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setWordWrap(False)
        self.setTextFormat(Qt.TextFormat.PlainText)
        super().setText(EM_DASH)

    # The full value is the widget's "text"; only the painted form is elided.
    def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
        self._full = str(text)
        self.setToolTip("" if self._full in ("", EM_DASH) else self._full)
        self.setAccessibleName(self._full)
        self._sync_elide()

    def text(self) -> str:  # noqa: N802 - Qt naming
        return self._full

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt naming
        hint = super().minimumSizeHint()
        return QSize(0, hint.height())

    def resizeEvent(self, event) -> None:  # noqa: N802, ANN001 - Qt signature
        super().resizeEvent(event)
        self._sync_elide()

    def _sync_elide(self) -> None:
        if not self._full:
            super().setText("")
            return
        width = max(self.width() - 2, 0)
        if width <= 0:
            super().setText(self._full)
            return
        metrics = self.fontMetrics()
        super().setText(metrics.elidedText(self._full, Qt.TextElideMode.ElideMiddle, width))


class SettingsView(PageBase):
    """Workspace / bucket / export / appearance blocks and the danger zone."""

    page_id = "settings"
    page_index = 4
    title_key = "page.settings.title"
    title_default = "SETTINGS / EXPORT"
    subtitle_key = "page.settings.subtitle"
    subtitle_default = "Workspace paths, the active bucket and the exported sync_map.toml."

    #: Commands out. The lead wires these to the controller/router; the view
    #: never calls a service itself.
    reloadRequested = Signal()
    previewRequested = Signal()
    exportRequested = Signal(str)
    clearRequested = Signal()
    bucketsRequested = Signal()
    fontScaleRequested = Signal(str)

    def __init__(
        self,
        translator: Translator,
        controller: SettingsController | None = None,
        parent: QWidget | None = None,
    ) -> None:
        self._controller: SettingsController | None = None
        self._snapshot: object | None = None
        self._plan: object | None = None
        self._report: object | None = None
        self._issues: tuple[object, ...] = ()
        self._paths: dict[str, str] = {}
        self._language: str | None = None
        self._theme: str | None = None
        self._font_scale = "standard"
        self._busy = False
        self._blocked = False
        self._exported_at: str | None = None
        # i18n key tables: (label widget, key, English default).
        self._card_titles: dict[str, tuple[QLabel, str, str]] = {}
        self._card_metas: dict[str, tuple[QLabel, str, str]] = {}
        self._field_labels: dict[str, tuple[QLabel, QWidget, str, str]] = {}
        self._notes: dict[str, tuple[QLabel, str, str]] = {}
        super().__init__(translator, parent)
        layout = self._content.layout()
        if layout is not None:
            layout.setStretchFactor(self._body, 1)
        if controller is not None:
            self.bind_controller(controller)

    # -- page construction -------------------------------------------------
    def build_body(self, parent: QWidget) -> QWidget:  # noqa: D401
        """The real page body (overrides the page body card)."""
        body = QFrame(parent)
        self._body = body
        body.setObjectName("settingsBody")
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        body.setMinimumSize(0, 0)

        outer = QVBoxLayout(body)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)

        # Error/warning strip (hidden when there is nothing to report).
        self.banner = QFrame(body)
        self.banner.setObjectName("settingsBanner")
        self.banner.setProperty("tone", "error")
        self.banner.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        banner_row = QHBoxLayout(self.banner)
        banner_row.setContentsMargins(12, 8, 12, 8)
        banner_row.setSpacing(10)
        self.banner_text = QLabel(self.banner)
        self.banner_text.setObjectName("settingsBannerText")
        self.banner_text.setWordWrap(True)
        self.banner_text.setMinimumWidth(0)
        banner_row.addWidget(self.banner_text, 1)
        self.banner.setVisible(False)
        outer.addWidget(self.banner)

        # Thin busy track (indeterminate; honest "working" state, no fake %).
        self.busy = QProgressBar(body)
        self.busy.setObjectName("settingsBusy")
        self.busy.setRange(0, 0)
        self.busy.setTextVisible(False)
        self.busy.setFixedHeight(4)
        self.busy.setVisible(False)
        outer.addWidget(self.busy)

        grid = QWidget(body)
        grid.setObjectName("settingsGrid")
        grid.setMinimumSize(0, 0)
        grid_layout = QHBoxLayout(grid)
        grid_layout.setContentsMargins(0, 0, 0, 0)
        grid_layout.setSpacing(18)

        left_col = QWidget(grid)
        left_col.setObjectName("settingsColumn")
        left_col.setMinimumWidth(0)
        left = QVBoxLayout(left_col)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(14)

        right_col = QWidget(grid)
        right_col.setObjectName("settingsColumn")
        right_col.setMinimumWidth(0)
        right = QVBoxLayout(right_col)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(14)

        left.addWidget(self._build_workspace_card(left_col))
        left.addWidget(self._build_bucket_card(left_col))
        left.addStretch(1)

        right.addWidget(self._build_export_card(right_col))
        right.addWidget(self._build_appearance_card(right_col))
        right.addStretch(1)

        grid_layout.addWidget(left_col, 5)
        grid_layout.addWidget(right_col, 4)
        outer.addWidget(grid, 1)

        # The destructive block spans the full sheet width: it is a sign-off
        # strip, not one setting among many.
        outer.addWidget(self._build_danger_card(body))

        self.foot_note = QLabel(body)
        self.foot_note.setObjectName("settingsFootNote")
        self.foot_note.setWordWrap(True)
        self.foot_note.setMinimumWidth(0)
        outer.addWidget(self.foot_note)

        # Intent only: every handler emits; the lead wires the controller.
        self.reload_button.clicked.connect(self.reload)
        self.preview_button.clicked.connect(self.previewRequested.emit)
        self.export_button.clicked.connect(self._on_export_clicked)
        self.buckets_button.clicked.connect(self.bucketsRequested.emit)
        self.clear_button.clicked.connect(self.clearRequested.emit)
        return body

    # -- card scaffolding --------------------------------------------------
    def _card(
        self,
        parent: QWidget,
        *,
        group: str,
        title_key: str,
        title_default: str,
        meta_key: str,
        meta_default: str,
        danger: bool = False,
    ) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame(parent)
        card.setObjectName("settingsDangerCard" if danger else "settingsCard")
        card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        card.setMinimumWidth(0)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(15, 12, 15, 14)
        layout.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(10)
        title = QLabel(card)
        title.setObjectName("settingsCardTitle")
        title.setMinimumWidth(0)
        meta = QLabel(card)
        meta.setObjectName("settingsCardMeta")
        meta.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(title, 1)
        head.addWidget(meta, 0)
        layout.addLayout(head)

        rule = QFrame(card)
        rule.setObjectName("settingsRule")
        rule.setFixedHeight(1)
        layout.addWidget(rule)

        body = QVBoxLayout()
        body.setSpacing(8)
        layout.addLayout(body)

        self._card_titles[group] = (title, title_key, title_default)
        self._card_metas[group] = (meta, meta_key, meta_default)
        return card, body

    def _field_row(
        self,
        layout: QVBoxLayout,
        *,
        parent: QWidget,
        group: str,
        label_key: str,
        label_default: str,
    ) -> _MetaValue:
        """Label + read-only elided mono value line."""
        row = QHBoxLayout()
        row.setSpacing(10)
        label = QLabel(parent)
        label.setObjectName("settingsFieldLabel")
        label.setMinimumWidth(0)
        edit = _MetaValue(parent)
        edit.setObjectName("settingsValueEdit")
        edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        edit.setText(EM_DASH)
        row.addWidget(label, 0)
        row.addWidget(edit, 1)
        layout.addLayout(row)
        self._field_labels[group] = (label, edit, label_key, label_default)
        return edit

    def _value_row(
        self,
        layout: QVBoxLayout,
        *,
        parent: QWidget,
        group: str,
        label_key: str,
        label_default: str,
        object_name: str = "settingsValueLabel",
    ) -> QLabel:
        row = QHBoxLayout()
        row.setSpacing(10)
        label = QLabel(parent)
        label.setObjectName("settingsFieldLabel")
        label.setMinimumWidth(0)
        value = QLabel(parent)
        value.setObjectName(object_name)
        value.setMinimumWidth(0)
        value.setWordWrap(True)
        value.setText(EM_DASH)
        row.addWidget(label, 0)
        row.addWidget(value, 1)
        layout.addLayout(row)
        self._field_labels[group] = (label, value, label_key, label_default)
        return value

    def _note(self, layout: QVBoxLayout, *, parent: QWidget, group: str, key: str, default: str) -> QLabel:
        note = QLabel(parent)
        note.setObjectName("settingsNote")
        note.setWordWrap(True)
        note.setMinimumWidth(0)
        layout.addWidget(note)
        self._notes[group] = (note, key, default)
        return note

    # -- cards -------------------------------------------------------------
    def _build_workspace_card(self, parent: QWidget) -> QFrame:
        card, body = self._card(
            parent,
            group="workspace",
            title_key="settings.workspace.title",
            title_default="WORKSPACE",
            meta_key="settings.workspace.meta",
            meta_default="LOCAL ONLY",
        )
        self._path_edits: dict[str, _MetaValue] = {}
        self._path_edits["data_dir"] = self._field_row(
            body,
            parent=card,
            group="path.data_dir",
            label_key="settings.field.data_dir",
            label_default="DATA DIR",
        )
        self._path_edits["workspace_db"] = self._field_row(
            body,
            parent=card,
            group="path.workspace_db",
            label_key="settings.field.workspace_db",
            label_default="WORKSPACE DB",
        )
        self._path_edits["log_path"] = self._field_row(
            body,
            parent=card,
            group="path.log_path",
            label_key="settings.field.log_path",
            label_default="LOG FILE",
        )
        self._note(
            body,
            parent=card,
            group="workspace",
            key="settings.workspace.note",
            default="Injected by the composition root; this sheet only reads them.",
        )
        self._workspace_actions = QHBoxLayout()
        self._workspace_actions.setSpacing(6)
        self._workspace_actions.addStretch(1)
        self.reload_button = QPushButton(card)
        self.reload_button.setObjectName("settingsReloadButton")
        self._workspace_actions.addWidget(self.reload_button, 0)
        body.addLayout(self._workspace_actions)
        return card

    def _build_bucket_card(self, parent: QWidget) -> QFrame:
        card, body = self._card(
            parent,
            group="bucket",
            title_key="settings.bucket.title",
            title_default="BUCKET PROFILE",
            meta_key="settings.bucket.meta",
            meta_default="READ ONLY",
        )
        self._bucket_edits: dict[str, QLineEdit] = {}
        for key, label_key, label_default in (
            ("name", "profiles.th.name", "NAME"),
            ("endpoint", "profiles.th.endpoint", "ENDPOINT"),
            ("bucket", "profiles.th.bucket", "BUCKET"),
            ("region", "profiles.th.region", "REGION"),
        ):
            self._bucket_edits[key] = self._field_row(
                body,
                parent=card,
                group=f"bucket.{key}",
                label_key=label_key,
                label_default=label_default,
            )
        self.bucket_empty = QLabel(card)
        self.bucket_empty.setObjectName("settingsEmpty")
        self.bucket_empty.setWordWrap(True)
        self.bucket_empty.setMinimumWidth(0)
        self.bucket_empty.setVisible(False)
        body.addWidget(self.bucket_empty)

        self.counts_label = QLabel(card)
        self.counts_label.setObjectName("settingsCounts")
        self.counts_label.setWordWrap(True)
        self.counts_label.setMinimumWidth(0)
        self.counts_label.setText(EM_DASH)
        body.addWidget(self.counts_label)

        self._bucket_actions = QHBoxLayout()
        self._bucket_actions.setSpacing(6)
        self._bucket_actions.addStretch(1)
        self.buckets_button = QPushButton(card)
        self.buckets_button.setObjectName("settingsBucketsButton")
        self._bucket_actions.addWidget(self.buckets_button, 0)
        body.addLayout(self._bucket_actions)

        self._note(
            body,
            parent=card,
            group="bucket",
            key="settings.bucket.note",
            default="Name, endpoint, bucket and region are edited on the Buckets page.",
        )
        return card

    def _build_export_card(self, parent: QWidget) -> QFrame:
        card, body = self._card(
            parent,
            group="export",
            title_key="settings.export.title",
            title_default="EXPORT",
            meta_key="settings.export.meta",
            meta_default="sync_map.toml",
        )
        self._path_edits["export_dir"] = self._field_row(
            body,
            parent=card,
            group="path.export_dir",
            label_key="settings.field.export_dir",
            label_default="DEFAULT EXPORT DIR",
        )

        grid = QWidget(card)
        grid.setObjectName("settingsExportGrid")
        grid.setMinimumWidth(0)
        grid_layout = QGridLayout(grid)
        grid_layout.setContentsMargins(0, 0, 0, 0)
        grid_layout.setHorizontalSpacing(10)
        grid_layout.setVerticalSpacing(6)
        self._export_values: dict[str, QLabel] = {}
        self._export_keys: dict[str, tuple[QLabel, str, str]] = {}
        for index, (key, key_label, key_default) in enumerate(
            (
                ("path", "settings.export.field.path", "PATH"),
                ("sha", "settings.export.field.sha", "SHA-256"),
                ("size", "settings.export.field.size", "SIZE"),
                ("recorded", "settings.export.field.recorded", "RECORDED"),
            )
        ):
            cell = QFrame(grid)
            cell.setObjectName("settingsExportCell")
            cell.setMinimumWidth(0)
            cell_layout = QVBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.setSpacing(1)
            caption = QLabel(cell)
            caption.setObjectName("settingsExportKey")
            caption.setMinimumWidth(0)
            value = _MetaValue(cell)
            value.setMinimumWidth(0)
            value.setText(EM_DASH)
            cell_layout.addWidget(caption)
            cell_layout.addWidget(value)
            grid_layout.addWidget(cell, index // 2, index % 2)
            self._export_values[key] = value
            self._export_keys[key] = (caption, key_label, key_default)
        grid_layout.setColumnStretch(0, 1)
        grid_layout.setColumnStretch(1, 1)
        body.addWidget(grid)

        plan = QFrame(card)
        plan.setObjectName("settingsPlan")
        plan.setMinimumWidth(0)
        plan_layout = QVBoxLayout(plan)
        plan_layout.setContentsMargins(10, 8, 10, 8)
        plan_layout.setSpacing(3)
        self.plan_summary = QLabel(plan)
        self.plan_summary.setObjectName("settingsPlanSummary")
        self.plan_summary.setWordWrap(True)
        self.plan_summary.setMinimumWidth(0)
        self.plan_issues = QLabel(plan)
        self.plan_issues.setObjectName("settingsPlanIssues")
        self.plan_issues.setWordWrap(True)
        self.plan_issues.setMinimumWidth(0)
        self.plan_issues.setVisible(False)
        plan_layout.addWidget(self.plan_summary)
        plan_layout.addWidget(self.plan_issues)
        body.addWidget(plan)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.preview_button = QPushButton(card)
        self.preview_button.setObjectName("settingsPreviewButton")
        self.export_button = QPushButton(card)
        self.export_button.setObjectName("settingsExportButton")
        actions.addWidget(self.preview_button, 0)
        actions.addWidget(self.export_button, 1)
        body.addLayout(actions)

        self.result_frame = QFrame(card)
        self.result_frame.setObjectName("settingsResult")
        self.result_frame.setProperty("state", "ok")
        self.result_frame.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        result_layout = QHBoxLayout(self.result_frame)
        result_layout.setContentsMargins(10, 7, 10, 7)
        result_layout.setSpacing(8)
        self.result_text = QLabel(self.result_frame)
        self.result_text.setObjectName("settingsResultText")
        self.result_text.setWordWrap(True)
        self.result_text.setMinimumWidth(0)
        result_layout.addWidget(self.result_text, 1)
        self.result_frame.setVisible(False)
        body.addWidget(self.result_frame)

        self._note(
            body,
            parent=card,
            group="export",
            key="settings.export.note",
            default="One local sync_map.toml, written atomically; nothing is uploaded.",
        )
        return card

    def _build_appearance_card(self, parent: QWidget) -> QFrame:
        card, body = self._card(
            parent,
            group="appearance",
            title_key="settings.appearance.title",
            title_default="APPEARANCE",
            meta_key="settings.appearance.meta",
            meta_default="UI.TOML",
        )
        self._appearance_values: dict[str, QLabel] = {}
        self._appearance_values["language"] = self._value_row(
            body,
            parent=card,
            group="appearance.language",
            label_key="settings.appearance.field.language",
            label_default="LANGUAGE",
        )
        self._appearance_values["theme"] = self._value_row(
            body,
            parent=card,
            group="appearance.theme",
            label_key="settings.appearance.field.theme",
            label_default="THEME",
        )
        font_row = QHBoxLayout()
        font_row.setSpacing(10)
        font_label = QLabel(card)
        font_label.setObjectName("settingsFieldLabel")
        font_label.setMinimumWidth(0)
        self.font_button = QPushButton(card)
        self.font_button.setObjectName("settingsFontButton")
        self.font_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.font_button.clicked.connect(self._open_font_menu)
        font_row.addWidget(font_label, 1)
        font_row.addWidget(self.font_button, 0)
        body.addLayout(font_row)
        self._field_labels["appearance.font"] = (
            font_label,
            self.font_button,
            "settings.appearance.field.font",
            "FONT SIZE",
        )
        self._note(
            body,
            parent=card,
            group="appearance",
            key="settings.appearance.note",
            default="Language and theme are switched from the top bar; this sheet is read-only.",
        )
        return card

    def _build_danger_card(self, parent: QWidget) -> QFrame:
        card, body = self._card(
            parent,
            group="danger",
            title_key="settings.danger.title",
            title_default="DANGER ZONE",
            meta_key="settings.danger.meta",
            meta_default="IRREVERSIBLE",
            danger=True,
        )
        self.danger_body = QLabel(card)
        self.danger_body.setObjectName("settingsDangerBody")
        self.danger_body.setWordWrap(True)
        self.danger_body.setMinimumWidth(0)

        row = QHBoxLayout()
        row.setSpacing(16)
        row.addWidget(self.danger_body, 1)
        self.clear_button = QPushButton(card)
        self.clear_button.setObjectName("settingsClearButton")
        row.addWidget(self.clear_button, 0)
        body.addLayout(row)
        return card

    # -- controller wiring (data in only) ----------------------------------
    def bind_controller(self, controller: SettingsController) -> None:
        """Render this controller's results; commands travel the other way."""
        self._controller = controller
        controller.settingsLoaded.connect(self.apply_snapshot)
        controller.exportPreviewed.connect(self.apply_export_plan)
        controller.exportFinished.connect(self.apply_export_report)
        controller.errorOccurred.connect(self.show_issues)
        controller.busyChanged.connect(self.set_busy)

    @property
    def controller(self) -> SettingsController | None:
        return self._controller

    # -- injected context --------------------------------------------------
    def set_paths(self, mapping: Mapping[str, object]) -> None:
        """Inject workspace/export paths (``PATH_KEYS``); no I/O happens here."""
        raw = dict(mapping or {})
        self._paths = {
            str(key): str(value)
            for key, value in raw.items()
            if value is not None and str(value)
        }
        self._render_paths()

    def set_appearance(
        self,
        language: str | None = None,
        theme: str | None = None,
        font_scale: str | None = None,
    ) -> None:
        """Inject the current language/theme/font-scale codes (i18n resolves labels)."""
        if language is not None:
            self._language = str(language)
        if theme is not None:
            self._theme = str(theme)
        if font_scale is not None:
            self._font_scale = str(font_scale)
        self._render_appearance()

    # -- data in -----------------------------------------------------------
    def apply_snapshot(self, snapshot: object) -> None:
        """Render ``SettingsSnapshot`` (bucket identity + per-status counts)."""
        self._snapshot = snapshot
        self._render_bucket()

    def apply_export_plan(self, plan: object) -> None:
        """Render ``ExportPlan`` (what the gate would write, or what blocks it)."""
        self._plan = plan
        self._render_plan()

    def apply_export_report(self, report: object) -> None:
        """Render ``ExportReport`` as the last-export metadata + result strip."""
        self._report = report
        self._exported_at = datetime.now().strftime("%Y-%m-%d %H:%M")
        self._set_blocked(False)
        self._render_export_meta()
        self._render_result()
        self.result_frame.setVisible(True)

    def show_issues(self, issues: object) -> None:
        """Render ``tuple[ValidationIssue, ...]`` in the error strip."""
        self._issues = tuple(issues or ())  # type: ignore[arg-type]
        if not self._issues:
            self.banner_text.setText("")
            self.banner.setVisible(False)
            return
        self.banner.setProperty("tone", "error")
        self.banner_text.setText(issues_text(self._translator, self._issues, limit=3))  # type: ignore[arg-type]
        self.banner.setVisible(True)
        _repolish(self.banner)

    def set_busy(self, busy: bool) -> None:
        """Show the thin busy track and freeze the actionable buttons."""
        self._busy = bool(busy)
        self.busy.setVisible(self._busy)
        self.reload_button.setEnabled(not self._busy)
        self.preview_button.setEnabled(not self._busy)
        self.export_button.setEnabled(not self._busy and not self._blocked)

    # -- rendering (text only) ---------------------------------------------
    def _render_paths(self) -> None:
        for key, edit in getattr(self, "_path_edits", {}).items():
            value = self._paths.get(key, "") or EM_DASH
            edit.setText(value)
            edit.setToolTip("" if value == EM_DASH else value)

    def _render_bucket(self) -> None:
        if not hasattr(self, "_bucket_edits"):
            return
        profile = getattr(self._snapshot, "profile", None) if self._snapshot is not None else None
        for key, edit in self._bucket_edits.items():
            raw = getattr(profile, key, "") if profile is not None else ""
            value = str(raw or "") or EM_DASH
            edit.setText(value)
            edit.setToolTip("" if value == EM_DASH else value)
        counts = getattr(self._snapshot, "counts", {}) or {}
        normalized = {str(key): int(value) for key, value in dict(counts).items()}
        total = int(sum(normalized.values()))
        self.counts_label.setText(
            self._translator.tr(
                "settings.bucket.counts",
                "{total} entries · {draft} draft · {uploaded} uploaded · "
                "{failed} failed · {disabled} disabled",
                total=total,
                draft=normalized.get("draft", 0),
                uploaded=normalized.get("uploaded", 0),
                failed=normalized.get("failed", 0),
                disabled=normalized.get("disabled", 0),
            )
        )
        has_profile = profile is not None
        self.bucket_empty.setVisible(not has_profile)
        self.counts_label.setVisible(has_profile)
        self.bucket_empty.setText(
            self._translator.tr(
                "settings.bucket.empty",
                "No active bucket profile yet. Add one on the Buckets page.",
            )
        )

    def _render_plan(self) -> None:
        if not hasattr(self, "plan_summary"):
            return
        if self._plan is None:
            self.plan_summary.setText(
                self._translator.tr(
                    "settings.export.plan.none",
                    "No plan preview yet — run PREVIEW PLAN.",
                )
            )
            self.plan_issues.setText("")
            self.plan_issues.setVisible(False)
            self._set_blocked(False)
            return
        entries = tuple(getattr(self._plan, "entries", ()) or ())
        issues = tuple(getattr(self._plan, "issues", ()) or ())
        excluded = int(getattr(self._plan, "excluded", 0) or 0)
        blocked = bool(getattr(self._plan, "blocking", False))
        self.plan_summary.setText(
            self._translator.tr(
                "settings.export.plan.summary",
                "{entries} entries · {excluded} excluded · {issues} issues",
                entries=len(entries),
                excluded=excluded,
                issues=len(issues),
            )
        )
        detail = issues_text(self._translator, issues, limit=3) if issues else ""
        self.plan_issues.setText(detail)
        self.plan_issues.setVisible(bool(detail))
        self._set_blocked(blocked, issue_count=len(issues))

    def _set_blocked(self, blocked: bool, *, issue_count: int = 0) -> None:
        self._blocked = bool(blocked)
        self.export_button.setEnabled(not self._blocked and not self._busy)
        if self._blocked:
            self.export_button.setToolTip(
                self._translator.tr(
                    "settings.export.plan.blocked",
                    "Export is blocked: {count} issue(s). Fix them first.",
                    count=issue_count,
                )
            )
        else:
            self.export_button.setToolTip("")

    def _render_export_meta(self) -> None:
        if not hasattr(self, "_export_values"):
            return
        report = self._report
        path = str(getattr(report, "path", "") or "") or EM_DASH
        sha = str(getattr(report, "sha256", "") or "") or EM_DASH
        size = getattr(report, "size", None)
        values = {
            "path": path,
            "sha": sha,
            "size": format_bytes(size),
            "recorded": self._exported_at or EM_DASH,
        }
        for key, value in values.items():
            label = self._export_values[key]
            label.setText(value)
            label.setToolTip("" if value == EM_DASH else value)

    def _render_result(self) -> None:
        if not hasattr(self, "result_frame"):
            return
        report = self._report
        if report is None:
            self.result_frame.setVisible(False)
            return
        entries = int(getattr(report, "entries", 0) or 0)
        size = format_bytes(getattr(report, "size", None))
        self.result_text.setText(
            self._translator.tr(
                "settings.export.result.ok",
                "EXPORTED {entries} entries · {size}",
                entries=entries,
                size=size,
            )
        )
        self.result_frame.setProperty("state", "ok")
        self.result_frame.setVisible(True)
        _repolish(self.result_frame)

    def _open_font_menu(self) -> None:
        menu = QMenu(self.font_button)
        options = (
            ("compact", "settings.font.compact", "COMPACT"),
            ("standard", "settings.font.standard", "STANDARD"),
            ("comfortable", "settings.font.comfortable", "COMFORTABLE"),
        )
        for scale, key, default in options:
            factor = FONT_SCALES[scale]
            action = menu.addAction(
                f"{self._translator.tr(key, default)} · {factor:.2f}"
            )
            action.setCheckable(True)
            action.setChecked(scale == self._font_scale)
            action.triggered.connect(
                lambda _checked=False, value=scale: self._choose_font(value)
            )
        menu.exec(self.font_button.mapToGlobal(self.font_button.rect().bottomLeft()))

    def _choose_font(self, scale: str) -> None:
        self._font_scale = scale
        self._render_appearance()
        self.fontScaleRequested.emit(scale)

    def _render_appearance(self) -> None:
        if not hasattr(self, "_appearance_values"):
            return
        language = self._language or ""
        if language:
            suffix = "zh" if language.lower().startswith("zh") else "en"
            language_text = self._translator.tr(f"lang.menu.{suffix}", language)
        else:
            language_text = EM_DASH
        theme = self._theme or ""
        if theme:
            theme_text = self._translator.tr(
                f"theme.{theme.replace('-', '_')}", theme.upper()
            )
        else:
            theme_text = EM_DASH
        self._appearance_values["language"].setText(language_text)
        self._appearance_values["theme"].setText(theme_text)
        if hasattr(self, "font_button"):
            key, default = {
                "compact": ("settings.font.compact", "COMPACT"),
                "standard": ("settings.font.standard", "STANDARD"),
                "comfortable": ("settings.font.comfortable", "COMFORTABLE"),
            }.get(self._font_scale, ("settings.font.standard", "STANDARD"))
            factor = FONT_SCALES.get(self._font_scale, 1.0)
            self.font_button.setText(
                f"{self._translator.tr(key, default)} · {factor:.2f}"
            )

    # -- commands ----------------------------------------------------------
    def reload(self) -> None:
        """Emit ``reloadRequested`` (the lead maps it to ``controller.load()``)."""
        self.reloadRequested.emit()

    def on_enter(self) -> None:
        """Router hook: a page visit asks for a fresh snapshot."""
        self.reload()

    def _on_export_clicked(self) -> None:
        if self._blocked or self._busy:
            return
        path = self._ask_export_path()
        if path:
            self.exportRequested.emit(path)

    def _ask_export_path(self) -> str | None:
        """Native save dialog; the only side effect is the returned string."""
        base = self._paths.get("export_dir", "")
        if not base:
            report_path = str(getattr(self._report, "path", "") or "")
            base = str(Path(report_path).parent) if report_path else ""
        initial = str(Path(base) / SYNC_MAP_NAME) if base else SYNC_MAP_NAME
        selected, _selected_filter = QFileDialog.getSaveFileName(
            self,
            self._translator.tr("export.file.dialog_title", "Save synced map"),
            initial,
            self._translator.tr(
                "export.file.filter", "sync_map.toml (*.toml);;All files (*)"
            ),
        )
        return str(selected) if selected else None

    # -- i18n --------------------------------------------------------------
    def retranslate(self, translator: Translator) -> None:
        """Swap every visible string; never recreate a widget."""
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

        if not hasattr(self, "reload_button"):
            return
        for label, key, default in self._card_titles.values():
            label.setText(translator.tr(key, default))
        for label, key, default in self._card_metas.values():
            label.setText(translator.tr(key, default))
        for label, _value, key, default in self._field_labels.values():
            label.setText(translator.tr(key, default))
            _value.setAccessibleName(label.text())
        for note, key, default in self._notes.values():
            note.setText(translator.tr(key, default))
        for caption, key, default in self._export_keys.values():
            caption.setText(translator.tr(key, default))

        self.reload_button.setText(translator.tr("settings.action.reload", "RELOAD"))
        self.preview_button.setText(
            translator.tr("settings.export.action.preview", "PREVIEW PLAN")
        )
        self.export_button.setText(
            translator.tr("settings.export.action.export", "EXPORT SYNC MAP")
        )
        self.buckets_button.setText(
            translator.tr("settings.bucket.action", "OPEN BUCKETS")
        )
        self.clear_button.setText(
            translator.tr("settings.danger.action", "CLEAR WORKSPACE")
        )
        self.banner_text.setAccessibleName(
            translator.tr("settings.error.aria", "Settings error")
        )
        self.danger_body.setText(
            translator.tr(
                "settings.danger.body",
                "Clears the local workspace: profiles, entries and upload state. "
                "Bucket objects and exported files are kept.",
            )
        )
        self.foot_note.setText(
            translator.tr(
                "settings.foot.note",
                "sync_map.toml is the only file the game server needs; "
                "explicit dest fields are never translated.",
            )
        )

        # Derived text (counts, last export, plan, appearance) re-renders from
        # the stored state so a language switch never loses the rendered data.
        self._render_paths()
        self._render_bucket()
        self._render_plan()
        self._render_export_meta()
        self._render_result()
        self._render_appearance()
        self.show_issues(self._issues)


__all__ = ["PATH_KEYS", "SettingsView"]
