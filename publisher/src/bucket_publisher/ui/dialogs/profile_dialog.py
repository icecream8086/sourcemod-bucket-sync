"""``ProfileDialog``: add/edit one bucket profile (identity fields only).

The four identity fields (``name`` / ``endpoint`` / ``bucket`` / ``region`` plus
``path_style``) are validated by ``CatalogService`` -- this dialog never guesses
a rule and never stores anything: ``SourcesController.create_profile`` /
``update_profile`` write the profile and the failure comes back as
``errorOccurred(tuple[ValidationIssue, ...])`` rendered inline through the
Translator.

Credentials are deliberately **not** part of this form (DOMAIN-MODEL section 2:
the catalog never stores credentials).

Design (2026-12 pass): the form is laid out as a field-sheet block -- mono
field labels above full-width inputs, a hard rule under the title, a
warning-toned inline validation banner and hard-edged buttons.  QSS lives in
``resources/styles/buckets.qss.tmpl`` under ``#profilesDialog...`` selectors.
"""

from __future__ import annotations

from typing import Any, Sequence

from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...domain.models import BucketProfile, ValidationIssue
from ..i18n.translator import Translator
from ..components import repolish as _repolish
from ..models.issues import issues_text




class ProfileDialog(QDialog):
    """Minimal identity form for one bucket profile."""

    def __init__(
        self,
        translator: Translator,
        controller: Any | None = None,
        profile: BucketProfile | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._translator = translator
        self._controller = controller
        self._profile = profile
        self._saving = False
        self._issues: tuple[ValidationIssue, ...] = ()

        self.setObjectName("profilesDialog")
        self.setModal(True)
        self.resize(640, 340)
        self._build_ui()
        self._populate()
        self._connect_controller()
        self.retranslate(translator)

    # -- construction ------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(26, 22, 26, 20)
        outer.setSpacing(10)

        self.title_label = QLabel(self)
        self.title_label.setObjectName("profilesDialogTitle")
        outer.addWidget(self.title_label)

        rule = QFrame(self)
        rule.setObjectName("profilesDialogRule")
        rule.setFixedHeight(1)
        rule.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        outer.addWidget(rule)
        outer.addSpacing(8)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(12)

        name_block, self.name_label, self.name_edit = self._field_block(
            "profilesDialogName", "profileName"
        )
        endpoint_block, self.endpoint_label, self.endpoint_edit = self._field_block(
            "profilesDialogEndpoint", "profileEndpoint"
        )
        bucket_block, self.bucket_label, self.bucket_edit = self._field_block(
            "profilesDialogBucket", "profileBucket"
        )
        region_block, self.region_label, self.region_edit = self._field_block(
            "profilesDialogRegion", "profileRegion"
        )
        grid.addWidget(name_block, 0, 0)
        grid.addWidget(endpoint_block, 0, 1)
        grid.addWidget(bucket_block, 1, 0)
        grid.addWidget(region_block, 1, 1)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        outer.addLayout(grid)

        path_row = QWidget(self)
        path_row.setObjectName("profilesDialogPathStyle")
        path_layout = QHBoxLayout(path_row)
        path_layout.setContentsMargins(0, 2, 0, 0)
        path_layout.setSpacing(10)
        self.path_style_label = QLabel(path_row)
        self.path_style_label.setObjectName("profilesDialogPathStyleLabel")
        self.path_style_check = QCheckBox(path_row)
        self.path_style_check.setObjectName("profilesDialogPathStyleCheck")
        self.path_style_check.setChecked(True)
        path_layout.addWidget(self.path_style_label)
        path_layout.addWidget(self.path_style_check)
        path_layout.addStretch(1)
        outer.addWidget(path_row)

        self.error_bar = QFrame(self)
        self.error_bar.setObjectName("profilesDialogBanner")
        error_layout = QHBoxLayout(self.error_bar)
        error_layout.setContentsMargins(12, 8, 12, 8)
        error_layout.setSpacing(10)
        self.error_label = QLabel(self.error_bar)
        self.error_label.setObjectName("profilesDialogError")
        self.error_label.setWordWrap(True)
        self.error_label.setMinimumWidth(0)
        error_layout.addWidget(self.error_label, 1)
        self.error_bar.setVisible(False)
        outer.addWidget(self.error_bar)
        outer.addStretch(1)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        self.cancel_button = QPushButton(self)
        self.cancel_button.setObjectName("profilesDialogCancel")
        self.save_button = QPushButton(self)
        self.save_button.setObjectName("profilesDialogSave")
        self.save_button.setDefault(True)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.save_button)
        outer.addLayout(buttons)

        self.save_button.clicked.connect(self._on_save)
        self.cancel_button.clicked.connect(self.reject)

    def _field_block(
        self, label_name: str, edit_name: str
    ) -> tuple[QWidget, QLabel, QLineEdit]:
        """One field-sheet cell: mono label above a full-width input."""
        block = QWidget(self)
        block.setObjectName("profilesDialogField")
        block.setMinimumWidth(0)
        column = QVBoxLayout(block)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(3)
        label = QLabel(block)
        label.setObjectName(label_name)
        edit = QLineEdit(block)
        edit.setObjectName(edit_name)
        edit.setMinimumWidth(0)
        column.addWidget(label)
        column.addWidget(edit)
        return block, label, edit

    def _populate(self) -> None:
        if self._profile is None:
            return
        self.name_edit.setText(self._profile.name)
        self.endpoint_edit.setText(self._profile.endpoint)
        self.bucket_edit.setText(self._profile.bucket)
        self.region_edit.setText(self._profile.region)
        self.path_style_check.setChecked(bool(self._profile.path_style))

    def _connect_controller(self) -> None:
        if self._controller is None:
            return
        saved = getattr(self._controller, "profileSaved", None)
        if saved is not None:
            saved.connect(self._on_profile_saved)
        errors = getattr(self._controller, "errorOccurred", None)
        if errors is not None:
            errors.connect(self._on_error)

    # -- state -------------------------------------------------------------
    def validation_issues(self) -> tuple[ValidationIssue, ...]:
        return self._issues

    def _render_issues(self, issues: Sequence[ValidationIssue]) -> None:
        self._issues = tuple(issues)
        if not self._issues:
            self.error_label.setText("")
            self.error_bar.setVisible(False)
            return
        self.error_bar.setVisible(True)
        self.error_label.setText(issues_text(self._translator, self._issues))
        self.error_label.setVisible(True)
        _repolish(self.error_bar)

    def _refresh_enabled(self) -> None:
        self.save_button.setEnabled(not self._saving)

    # -- submit ------------------------------------------------------------
    def _on_save(self) -> None:
        name = self.name_edit.text().strip()
        endpoint = self.endpoint_edit.text().strip()
        bucket = self.bucket_edit.text().strip()
        region = self.region_edit.text().strip()
        path_style = self.path_style_check.isChecked()
        if self._controller is None:
            self.accept()
            return
        self._saving = True
        self._refresh_enabled()
        if self._profile is None or self._profile.id is None:
            self._controller.create_profile(
                name, endpoint, bucket, region, path_style=path_style
            )
        else:
            self._controller.update_profile(
                int(self._profile.id),
                name=name,
                endpoint=endpoint,
                bucket=bucket,
                region=region,
                path_style=path_style,
            )

    def _on_profile_saved(self, _profile: object) -> None:
        if self._saving:
            self._saving = False
            self.accept()

    def _on_error(self, issues: object) -> None:
        if not self._saving:
            return
        self._saving = False
        self._render_issues(tuple(issues or ()))  # type: ignore[arg-type]
        self._refresh_enabled()

    # -- i18n --------------------------------------------------------------
    def retranslate(self, translator: Translator) -> None:
        self._translator = translator
        title = (
            translator.tr("profile.dialog.title", "NEW BUCKET PROFILE")
            if self._profile is None
            else translator.tr("profile.dialog.edit_title", "EDIT BUCKET PROFILE")
        )
        self.setWindowTitle(title)
        self.title_label.setText(title)
        self.name_label.setText(translator.tr("profile.field.name", "name"))
        self.endpoint_label.setText(
            translator.tr("profile.field.endpoint", "endpoint")
        )
        self.bucket_label.setText(translator.tr("profile.field.bucket", "bucket"))
        self.region_label.setText(translator.tr("profile.field.region", "region"))
        self.path_style_label.setText(
            translator.tr("profile.field.path_style", "path-style")
        )
        self.path_style_check.setText(
            translator.tr("profile.field.path_style.check", "use path addressing")
        )
        self.name_edit.setPlaceholderText(
            translator.tr("profile.field.name.placeholder", "local minio")
        )
        self.endpoint_edit.setPlaceholderText(
            translator.tr(
                "profile.field.endpoint.placeholder", "http://127.0.0.1:9000"
            )
        )
        self.bucket_edit.setPlaceholderText(
            translator.tr("profile.field.bucket.placeholder", "addons")
        )
        self.region_edit.setPlaceholderText(
            translator.tr("profile.field.region.placeholder", "us-east-1")
        )
        self.save_button.setText(translator.tr("common.save", "SAVE"))
        self.cancel_button.setText(translator.tr("common.cancel", "CANCEL"))
        for label, edit in (
            (self.name_label, self.name_edit),
            (self.endpoint_label, self.endpoint_edit),
            (self.bucket_label, self.bucket_edit),
            (self.region_label, self.region_edit),
        ):
            edit.setAccessibleName(label.text())
        self._render_issues(self._issues)


__all__ = ["ProfileDialog"]
