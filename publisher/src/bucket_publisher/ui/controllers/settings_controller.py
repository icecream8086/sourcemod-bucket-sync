"""``SettingsController``: the M1 subset of the Settings/Export contract.

Only the export half is implemented here (the bucket form lives on
``SourcesView`` in M1; the full settings page is the lead's composition job):

* ``load()`` -> ``settingsLoaded(SettingsSnapshot)`` (profile + per-status counts);
* ``preview_export()`` -> ``exportPreviewed(ExportPlan)`` (what the §4.6 gate
  would write and what blocks it -- read-only, nothing is written);
* ``export_now(path)`` -> ``exportFinished(ExportReport)``.

Every call runs through ``TaskRunner``; failures arrive as
``errorOccurred(tuple[ValidationIssue, ...])``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from PySide6.QtCore import Signal

from ...domain.models import BucketProfile, EntryStatus
from .base import ControllerBase, UiError


@dataclass(frozen=True, slots=True)
class SettingsSnapshot:
    """What the settings page shows after ``load()``."""

    profile: BucketProfile | None
    counts: Mapping[EntryStatus, int]
    active_profile_id: int | None

    @property
    def total(self) -> int:
        return int(sum(int(value) for value in self.counts.values()))


class SettingsController(ControllerBase):
    """Export preview/execute plus the profile summary for the settings page."""

    settingsLoaded = Signal(object)   # SettingsSnapshot
    exportPreviewed = Signal(object)  # ExportPlan
    exportFinished = Signal(object)   # ExportReport

    def __init__(
        self,
        catalog_service: Any,
        export_service: Any,
        translator: object | None = None,
        runner: Any | None = None,
        parent: Any | None = None,
        *,
        profile_id: int | None = None,
    ) -> None:
        super().__init__(translator, runner, parent)
        self._catalog = catalog_service
        self._export = export_service
        self._profile_id = profile_id

    # -- state -------------------------------------------------------------
    @property
    def profile_id(self) -> int | None:
        return self._profile_id

    def set_profile(self, profile_id: int | None) -> None:
        self._profile_id = None if profile_id is None else int(profile_id)

    def _resolve_profile(self) -> BucketProfile | None:
        if self._profile_id is not None:
            return self._catalog.get_profile(int(self._profile_id))
        return self._catalog.active_profile()

    def _require_profile_id(self) -> int:
        profile = self._resolve_profile()
        if profile is None or profile.id is None:
            raise UiError("no active bucket profile", code="PROFILE_REQUIRED")
        return int(profile.id)

    # -- queries -----------------------------------------------------------
    def load(self) -> None:
        catalog = self._catalog
        explicit = self._profile_id

        def work() -> SettingsSnapshot:
            profile = (
                catalog.get_profile(int(explicit))
                if explicit is not None
                else catalog.active_profile()
            )
            if profile is None or profile.id is None:
                return SettingsSnapshot(
                    profile=None, counts={}, active_profile_id=catalog.active_profile_id()
                )
            stats = catalog.stats(int(profile.id))
            return SettingsSnapshot(
                profile=profile,
                counts=dict(stats.counts),
                active_profile_id=catalog.active_profile_id(),
            )

        self._submit(work, on_done=self.settingsLoaded.emit)

    def preview_export(self) -> None:
        export = self._export

        def work() -> Any:
            return export.plan_export(self._require_profile_id())

        self._submit(work, on_done=self.exportPreviewed.emit)

    # -- commands ----------------------------------------------------------
    def export_now(self, path: str) -> None:
        export = self._export

        def work() -> Any:
            return export.export(self._require_profile_id(), path)

        self._submit(work, on_done=self.exportFinished.emit)


__all__ = ["SettingsController", "SettingsSnapshot"]
