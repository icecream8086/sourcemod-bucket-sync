"""``SourcesView``: the Buckets sheet -- active-bucket hero + profile ledger.

M1 scope (task-6) stays exactly the same: the page renders what
``SourcesController.profilesChanged((profiles, active_id))`` publishes and only
forwards intent:

* add / edit -> :class:`ProfileDialog` (identity fields; validation errors come
  back as ``errorOccurred`` and are shown inline by the dialog);
* delete -> a confirmation dialog first (二次确认), then
  ``SourcesController.delete_profile``;
* set active -> ``SourcesController.set_active`` (writes ``config.toml``).

The 2026-12 design pass rebuilds the *presentation* as a field-operations sheet
(``prototype/index.html`` ``data-view="sources"``): a hard-ruled hero card for
the active bucket, a compact mono action bar, a dense profile ledger with an
active-row marker, a dashed empty state and an inline issue strip.  QSS lives in
``resources/styles/buckets.qss.tmpl`` (``#buckets...`` / ``#profiles...`` only).

Text only lives in ``retranslate``; widgets are never rebuilt (the table *rows*
are re-rendered, exactly as before).
"""

from __future__ import annotations

from typing import Any, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ...domain.models import BucketProfile
from ..controllers.sources_controller import SourcesController
from ..dialogs.profile_dialog import ProfileDialog
from ..format import EM_DASH
from ..i18n.translator import Translator
from ..components import repolish as _repolish
from ..models.issues import issues_text
from .base import PageBase

PROFILE_ID_ROLE = int(Qt.ItemDataRole.UserRole)

_COLUMN_KEYS: tuple[tuple[str, str], ...] = (
    ("profiles.th.name", "NAME"),
    ("profiles.th.endpoint", "ENDPOINT"),
    ("profiles.th.bucket", "BUCKET"),
    ("profiles.th.region", "REGION"),
    ("profiles.th.active", "ACTIVE"),
)

#: (translation key, English default, attribute suffix) for the hero field strip.
_HERO_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("profiles.th.endpoint", "ENDPOINT", "endpoint"),
    ("profiles.th.bucket", "BUCKET", "bucket"),
    ("profiles.th.region", "REGION", "region"),
    ("profile.field.path_style", "path-style", "path"),
)

# Sheet metrics (pixels only -- no calc(), UI-LAYER section 6).
_ROW_HEIGHT = 30
_HEADER_HEIGHT = 34
_MAX_VISIBLE_ROWS = 9
_HERO_PLATE = 60




class _ElidedValue(QLabel):
    """Mono value that middle-elides to the cell width (full text in tooltip)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = ""
        self.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.setMinimumWidth(0)

    def full_text(self) -> str:
        return self._full_text

    def setText(self, text: str) -> None:  # noqa: N802 - Qt naming
        self._full_text = text or ""
        self.setToolTip(self._full_text)
        super().setText(self._full_text)
        self._apply_elision()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._apply_elision()

    def _apply_elision(self) -> None:
        if not self._full_text:
            return
        elided = self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideMiddle, max(0, self.width())
        )
        super().setText(elided)


class SourcesView(PageBase):
    """Buckets sheet: active-bucket hero + profile ledger + identity CRUD."""

    page_id = "sources"
    page_index = 3
    title_key = "page.sources.title"
    title_default = "BUCKET PROFILES"
    subtitle_key = "page.sources.subtitle"
    subtitle_default = "S3 / R2 / MinIO identities and the active bucket."

    def __init__(
        self,
        translator: Translator,
        controller: SourcesController | None = None,
        parent: QWidget | None = None,
    ) -> None:
        self._controller: SourcesController | None = None
        self._profiles: list[BucketProfile] = []
        self._active_id: int | None = None
        self._last_issues: tuple[Any, ...] = ()
        self._busy = False
        self._head_titles: list[tuple[QLabel, str, str]] = []
        self._hero_keys: list[tuple[QLabel, str, str]] = []
        super().__init__(translator, parent)
        if controller is not None:
            self.bind_controller(controller)

    # -- page construction -------------------------------------------------
    def build_body(self, parent: QWidget) -> QWidget:  # noqa: D401
        """The real page body (overrides the page body card)."""
        body = QFrame(parent)
        self._body = body
        body.setObjectName("bucketsBody")
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        body.setMinimumSize(0, 0)

        outer = QVBoxLayout(body)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # 1. "ACTIVE" section head + hero card -----------------------------
        hero_head, _hero_title, hero_meta = self._build_section_head(
            body, "bucketsHero", "profiles.th.active", "ACTIVE"
        )
        hero_meta.setText("S3")
        outer.addWidget(hero_head)
        outer.addSpacing(8)
        outer.addWidget(self._build_hero(body))
        outer.addSpacing(18)

        # 2. compact action bar --------------------------------------------
        outer.addWidget(self._build_actions(body))
        outer.addSpacing(18)

        # 3. "PROFILES" section head + ledger ------------------------------
        profiles_head, _profiles_title, profiles_meta = self._build_section_head(
            body, "bucketsProfiles", "profiles.table.aria", "Bucket profiles"
        )
        self._profiles_meta = profiles_meta
        outer.addWidget(profiles_head)
        outer.addSpacing(8)
        outer.addWidget(self._build_table(body))
        outer.addSpacing(8)
        outer.addWidget(self._build_empty(body))
        outer.addSpacing(8)
        outer.addWidget(self._build_message(body))
        outer.addStretch(1)

        self.add_button.clicked.connect(self.open_new_profile_dialog)
        self.edit_button.clicked.connect(self.open_edit_profile_dialog)
        self.delete_button.clicked.connect(self._on_delete_clicked)
        self.activate_button.clicked.connect(self._on_activate_clicked)
        self._update_empty_state()
        return body

    def _build_section_head(
        self,
        parent: QWidget,
        prefix: str,
        title_key: str,
        title_default: str,
    ) -> tuple[QWidget, QLabel, QLabel]:
        """A field-sheet section head: mono stamp, hard rule, right-aligned meta."""
        head = QWidget(parent)
        head.setObjectName(f"{prefix}Head")
        row = QHBoxLayout(head)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)

        title = QLabel(head)
        title.setObjectName(f"{prefix}Title")
        rule = QFrame(head)
        rule.setObjectName(f"{prefix}Rule")
        rule.setFixedHeight(1)
        rule.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        meta = QLabel(head)
        meta.setObjectName(f"{prefix}Meta")

        row.addWidget(title)
        row.addWidget(rule, 1)
        row.addWidget(meta)
        self._head_titles.append((title, title_key, title_default))
        return head, title, meta

    def _build_hero(self, parent: QWidget) -> QWidget:
        hero = QFrame(parent)
        hero.setObjectName("bucketsHero")
        hero.setProperty("state", "empty")
        hero.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._hero = hero

        row = QHBoxLayout(hero)
        row.setContentsMargins(14, 14, 16, 14)
        row.setSpacing(16)

        plate = QLabel("S3", hero)
        plate.setObjectName("bucketsHeroPlate")
        plate.setAlignment(Qt.AlignmentFlag.AlignCenter)
        plate.setFixedSize(_HERO_PLATE, _HERO_PLATE)
        plate.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._hero_plate = plate
        row.addWidget(plate, 0, Qt.AlignmentFlag.AlignTop)

        main = QVBoxLayout()
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(5)

        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(10)
        name = QLabel(hero)
        name.setObjectName("bucketsHeroName")
        name.setMinimumWidth(0)
        self._hero_name = name
        pill = QLabel("", hero)
        pill.setObjectName("bucketsHeroPill")
        pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pill.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._hero_pill = pill
        name_row.addWidget(name)
        name_row.addWidget(pill, 0, Qt.AlignmentFlag.AlignVCenter)
        name_row.addStretch(1)
        main.addLayout(name_row)

        hint = QLabel(hero)
        hint.setObjectName("bucketsHeroHint")
        hint.setWordWrap(True)
        hint.setMinimumWidth(0)
        self._hero_hint = hint
        main.addWidget(hint)

        fields = QFrame(hero)
        fields.setObjectName("bucketsHeroFields")
        strip = QHBoxLayout(fields)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.setSpacing(14)
        for index, (key, default, attribute) in enumerate(_HERO_FIELDS):
            if index:
                separator = QFrame(fields)
                separator.setObjectName("bucketsHeroFieldRule")
                separator.setFixedWidth(1)
                separator.setSizePolicy(
                    QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding
                )
                strip.addWidget(separator)
            cell = QWidget(fields)
            cell.setObjectName("bucketsHeroField")
            cell.setMinimumWidth(0)
            column = QVBoxLayout(cell)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(1)
            label = QLabel(cell)
            label.setObjectName("bucketsHeroFieldKey")
            if attribute == "endpoint":
                value: QLabel = _ElidedValue(cell)
            else:
                value = QLabel(cell)
                value.setMinimumWidth(0)
            value.setObjectName("bucketsHeroFieldValue")
            column.addWidget(label)
            column.addWidget(value)
            strip.addWidget(cell, 2 if index == 0 else 1)
            self._hero_keys.append((label, key, default))
            setattr(self, f"_hero_{attribute}_value", value)
        main.addWidget(fields)

        row.addLayout(main, 1)
        return hero

    def _build_actions(self, parent: QWidget) -> QWidget:
        bar = QWidget(parent)
        bar.setObjectName("bucketsActions")
        row = QHBoxLayout(bar)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        self.add_button = QPushButton(bar)
        self.add_button.setObjectName("profilesAddButton")
        self.edit_button = QPushButton(bar)
        self.edit_button.setObjectName("profilesEditButton")
        self.delete_button = QPushButton(bar)
        self.delete_button.setObjectName("profilesDeleteButton")
        self.activate_button = QPushButton(bar)
        self.activate_button.setObjectName("profilesActivateButton")
        for button in (
            self.edit_button,
            self.delete_button,
            self.activate_button,
        ):
            button.setEnabled(False)

        row.addWidget(self.add_button)
        row.addWidget(self.edit_button)
        row.addWidget(self.delete_button)
        row.addWidget(self.activate_button)
        row.addStretch(1)
        return bar

    def _build_table(self, parent: QWidget) -> QWidget:
        table = QTableWidget(0, len(_COLUMN_KEYS), parent)
        self.table = table
        table.setObjectName("profilesTable")
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setWordWrap(False)
        table.setSortingEnabled(False)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.setCornerButtonEnabled(False)
        table.setMinimumWidth(0)
        table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        table.verticalHeader().setDefaultSectionSize(_ROW_HEIGHT)

        header = table.horizontalHeader()
        header.setFixedHeight(_HEADER_HEIGHT)
        header.setHighlightSections(False)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.resizeSection(0, 168)
        header.resizeSection(2, 132)
        header.resizeSection(3, 124)
        header.resizeSection(4, 108)
        self._fit_table_height()

        table.itemSelectionChanged.connect(self._on_selection_changed)
        table.doubleClicked.connect(lambda _index: self.open_edit_profile_dialog())
        return table

    def _build_empty(self, parent: QWidget) -> QWidget:
        frame = QFrame(parent)
        frame.setObjectName("profilesEmpty")
        self.empty_frame = frame
        row = QHBoxLayout(frame)
        row.setContentsMargins(18, 16, 18, 16)
        row.setSpacing(18)

        index = QLabel("00", frame)
        index.setObjectName("profilesEmptyIndex")
        index.setAlignment(Qt.AlignmentFlag.AlignTop)
        index.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.empty_index = index

        self.empty_label = QLabel(frame)
        self.empty_label.setObjectName("profilesEmptyBody")
        self.empty_label.setWordWrap(True)
        self.empty_label.setMinimumWidth(0)

        row.addWidget(index, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.empty_label, 1)
        return frame

    def _build_message(self, parent: QWidget) -> QWidget:
        bar = QFrame(parent)
        bar.setObjectName("profilesMessageBar")
        self.message_bar = bar
        row = QHBoxLayout(bar)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(10)
        self.message_label = QLabel(bar)
        self.message_label.setObjectName("profilesMessage")
        self.message_label.setWordWrap(True)
        self.message_label.setMinimumWidth(0)
        row.addWidget(self.message_label, 1)
        bar.setVisible(False)
        return bar

    def _fit_table_height(self) -> None:
        """Fixed sheet height: grow with rows up to ``_MAX_VISIBLE_ROWS`` then scroll."""
        rows = max(1, min(len(self._profiles), _MAX_VISIBLE_ROWS))
        self.table.setFixedHeight(_HEADER_HEIGHT + rows * _ROW_HEIGHT + 2)

    # -- controller wiring -------------------------------------------------
    def bind_controller(self, controller: SourcesController) -> None:
        self._controller = controller
        controller.profilesChanged.connect(self._on_profiles_changed)
        controller.errorOccurred.connect(self.show_issues)
        controller.busyChanged.connect(self.set_busy)

    @property
    def controller(self) -> SourcesController | None:
        return self._controller

    # -- data in -----------------------------------------------------------
    def _on_profiles_changed(self, payload: object) -> None:
        profiles, active_id = payload  # type: ignore[misc]
        self.apply_profiles(tuple(profiles), active_id)

    def apply_profiles(
        self, profiles: Sequence[BucketProfile], active_id: int | None
    ) -> None:
        """Render the profile rows and the hero (controller result, GUI thread)."""
        self._profiles = list(profiles)
        self._active_id = None if active_id is None else int(active_id)
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._profiles))
        for row, profile in enumerate(self._profiles):
            is_active = self._active_id is not None and profile.id == self._active_id
            texts = (
                profile.name,
                profile.endpoint,
                profile.bucket,
                profile.region,
                self._active_marker(is_active),
            )
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                if column == 0 and profile.id is not None:
                    item.setData(PROFILE_ID_ROLE, int(profile.id))
                if column == 4:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if is_active:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                item.setToolTip(text)
                self.table.setItem(row, column, item)
            self.table.setRowHeight(row, _ROW_HEIGHT)
        self.table.blockSignals(False)
        self._profiles_meta.setText(f"{len(self._profiles):02d}")
        self._fit_table_height()
        self._render_hero()
        self._on_selection_changed()
        self._update_empty_state()

    def _active_profile(self) -> BucketProfile | None:
        if self._active_id is None:
            return None
        for profile in self._profiles:
            if profile.id == self._active_id:
                return profile
        return None

    def _render_hero(self) -> None:
        profile = self._active_profile()
        values = (
            self._hero_endpoint_value,
            self._hero_bucket_value,
            self._hero_region_value,
            self._hero_path_value,
        )
        if profile is None:
            self._hero.setProperty("state", "empty")
            self._hero_name.setText(EM_DASH)
            self._hero_pill.setVisible(False)
            for value in values:
                value.setText(EM_DASH)
            self._hero_hint.setText(self._hero_hint_text())
            self._hero_hint.setVisible(True)
        else:
            self._hero.setProperty("state", "active")
            self._hero_name.setText(profile.name)
            self._hero_pill.setText(
                self._translator.tr("profiles.active.yes", "● active")
            )
            self._hero_pill.setVisible(True)
            self._hero_endpoint_value.setText(profile.endpoint or EM_DASH)
            self._hero_bucket_value.setText(profile.bucket or EM_DASH)
            self._hero_region_value.setText(profile.region or EM_DASH)
            self._hero_path_value.setText(
                "ON" if profile.path_style else "OFF"
            )
            self._hero_hint.setVisible(False)
        for widget in (
            self._hero,
            self._hero_plate,
            self._hero_name,
            self._hero_hint,
        ):
            _repolish(widget)

    def _hero_hint_text(self) -> str:
        if not self._profiles:
            return "→ " + self._translator.tr(
                "profiles.action.add", "NEW PROFILE"
            )
        return "→ " + self._translator.tr("profiles.action.activate", "SET ACTIVE")

    def show_issues(self, issues: object) -> None:
        self._last_issues = tuple(issues or ())  # type: ignore[assignment]
        if not self._last_issues:
            self.message_label.setText("")
            self.message_bar.setVisible(False)
            return
        self.message_bar.setVisible(True)
        self.message_label.setText(
            issues_text(self._translator, self._last_issues)  # type: ignore[arg-type]
        )

    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self._update_empty_state()

    def refresh(self) -> None:
        if self._controller is not None:
            self._controller.refresh()

    def on_enter(self) -> None:
        self.refresh()

    def _update_empty_state(self) -> None:
        empty = not self._profiles and not self._busy
        self.empty_frame.setVisible(empty)
        self.table.setVisible(not empty)

    # -- selection ---------------------------------------------------------
    def selected_profile(self) -> BucketProfile | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._profiles):
            return self._profiles[row]
        return None

    def _on_selection_changed(self, *_args: object) -> None:
        profile = self.selected_profile()
        has_selection = profile is not None
        self.edit_button.setEnabled(has_selection)
        self.delete_button.setEnabled(has_selection)
        self.activate_button.setEnabled(
            has_selection
            and (profile.id is not None and profile.id != self._active_id)
        )

    # -- actions -----------------------------------------------------------
    def open_new_profile_dialog(self) -> None:
        dialog = ProfileDialog(self._translator, self._controller, parent=self)
        dialog.exec()

    def open_edit_profile_dialog(self) -> None:
        profile = self.selected_profile()
        if profile is None:
            return
        dialog = ProfileDialog(
            self._translator, self._controller, profile=profile, parent=self
        )
        dialog.exec()

    def _on_delete_clicked(self) -> None:
        if self._controller is None:
            return
        profile = self.selected_profile()
        if profile is None or profile.id is None:
            return
        if not self._confirm_delete(profile):
            return
        self._controller.delete_profile(int(profile.id))

    def _on_activate_clicked(self) -> None:
        if self._controller is None:
            return
        profile = self.selected_profile()
        if profile is None or profile.id is None:
            return
        self._controller.set_active(int(profile.id))

    def _confirm_delete(self, profile: BucketProfile) -> bool:
        answer = QMessageBox.question(
            self,
            self._translator.tr("profiles.delete.title", "DELETE BUCKET PROFILE"),
            self._translator.tr(
                "profiles.delete.body",
                "Delete profile {name}? Its local entries and drafts are removed "
                "too; bucket objects and exported files are kept.",
                name=profile.name,
            ),
        )
        return answer == QMessageBox.StandardButton.Yes

    # -- i18n --------------------------------------------------------------
    def retranslate(self, translator: Translator) -> None:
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

        if not hasattr(self, "add_button"):
            return
        self.add_button.setText(
            translator.tr("profiles.action.add", "NEW PROFILE")
        )
        self.edit_button.setText(translator.tr("profiles.action.edit", "EDIT"))
        self.delete_button.setText(
            translator.tr("profiles.action.delete", "DELETE")
        )
        self.activate_button.setText(
            translator.tr("profiles.action.activate", "SET ACTIVE")
        )
        for label, key, default in self._head_titles:
            label.setText(translator.tr(key, default))
        for label, key, default in self._hero_keys:
            label.setText(translator.tr(key, default))
        self.table.setHorizontalHeaderLabels(
            [translator.tr(key, default) for key, default in _COLUMN_KEYS]
        )
        self.table.setAccessibleName(
            translator.tr("profiles.table.aria", "Bucket profiles")
        )
        self._profiles_meta.setToolTip(
            translator.tr("profiles.table.aria", "Bucket profiles")
        )
        self.empty_label.setText(
            translator.tr(
                "profiles.empty",
                "No bucket profile yet: add one to publish anything.",
            )
        )
        self.apply_profiles(self._profiles, self._active_id)
        self.show_issues(self._last_issues)

    def _active_marker(self, is_active: bool) -> str:
        if is_active:
            return self._translator.tr("profiles.active.yes", "● active")
        return self._translator.tr("profiles.active.no", "—")


__all__ = ["PROFILE_ID_ROLE", "SourcesView"]
