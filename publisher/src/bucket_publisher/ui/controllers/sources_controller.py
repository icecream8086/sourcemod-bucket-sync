"""``SourcesController``: bucket-profile list + identity CRUD + active profile.

M1 scope (task-6): the Sources page shows the configured bucket profiles and
lets the user add/edit/delete one and mark it active.  Identity validation and
the natural-key conflict stay in ``CatalogService`` -- this controller only
forwards intent and publishes:

* ``profilesChanged((tuple[BucketProfile, ...], active_id | None))``;
* ``profileSaved(BucketProfile)`` / ``profileDeleted(int)`` /
  ``activeChanged(int | None)``;
* ``errorOccurred(tuple[ValidationIssue, ...])`` inherited from the base.

Delete always goes through the view's confirmation dialog first: the controller
method itself is the "already confirmed" step.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Signal

from .base import ControllerBase


class SourcesController(ControllerBase):
    """Application-service bridge for the bucket-profile list."""

    #: ``(profiles, active_profile_id)`` snapshot.
    profilesChanged = Signal(object)
    profileSaved = Signal(object)
    profileDeleted = Signal(int)
    activeChanged = Signal(object)

    def __init__(
        self,
        catalog_service: Any,
        translator: object | None = None,
        runner: Any | None = None,
        parent: Any | None = None,
    ) -> None:
        super().__init__(translator, runner, parent)
        self._catalog = catalog_service

    # -- queries -----------------------------------------------------------
    def load(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        """Read the profile list + the configured active id."""
        catalog = self._catalog

        def work() -> tuple[tuple[Any, ...], int | None]:
            return tuple(catalog.list_profiles()), catalog.active_profile_id()

        self._submit(work, on_done=self._on_profiles)

    def _on_profiles(self, payload: tuple[tuple[Any, ...], int | None]) -> None:
        profiles, active_id = payload
        self.profilesChanged.emit((profiles, active_id))

    # -- commands ----------------------------------------------------------
    def create_profile(
        self,
        name: str,
        endpoint: str,
        bucket: str,
        region: str,
        *,
        path_style: bool = True,
    ) -> None:
        """Insert one profile; identity errors come back as ``errorOccurred``."""
        catalog = self._catalog

        def work() -> Any:
            return catalog.create_profile(
                name,
                endpoint,
                bucket,
                region,
                path_style=path_style,
            )

        self._submit(work, on_done=self._on_saved)

    def update_profile(
        self,
        profile_id: int,
        *,
        name: str | None = None,
        endpoint: str | None = None,
        bucket: str | None = None,
        region: str | None = None,
        path_style: bool | None = None,
    ) -> None:
        """Update the identity fields; ``None`` leaves a field unchanged."""
        catalog = self._catalog

        def work() -> Any:
            return catalog.update_profile(
                int(profile_id),
                name=name,
                endpoint=endpoint,
                bucket=bucket,
                region=region,
                path_style=path_style,
            )

        self._submit(work, on_done=self._on_saved)

    def delete_profile(self, profile_id: int) -> None:
        """Delete one profile (the view has already asked for confirmation)."""
        catalog = self._catalog
        target = int(profile_id)

        def work() -> int:
            catalog.delete_profile(target)
            return target

        self._submit(work, on_done=self._on_deleted)

    def set_active(self, profile_id: int | None) -> None:
        """Write ``config.toml [workspace] active_profile_id``."""
        catalog = self._catalog
        target = None if profile_id is None else int(profile_id)

        def work() -> int | None:
            catalog.set_active_profile(target)
            return target

        self._submit(work, on_done=self._on_active)

    # -- settle handlers ---------------------------------------------------
    def _on_saved(self, profile: Any) -> None:
        self.profileSaved.emit(profile)
        self.refresh()

    def _on_deleted(self, profile_id: int) -> None:
        self.profileDeleted.emit(int(profile_id))
        self.refresh()

    def _on_active(self, profile_id: int | None) -> None:
        self.activeChanged.emit(profile_id)
        self.refresh()


__all__ = ["SourcesController"]
