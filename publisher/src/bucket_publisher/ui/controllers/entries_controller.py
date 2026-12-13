"""``EntriesController``: intent in, application use cases out, signals back.

Owns the Entries page contract from UI-LAYER section 4 (the M1 subset):

* every catalog/IO call runs on ``TaskRunner`` (never on the GUI thread);
* results come back as Qt signals on the GUI thread: ``entriesChanged``,
  ``imported``, ``exported``, ``entrySaved``, ``deleted``, ``probed``;
* failures arrive as ``errorOccurred(tuple[ValidationIssue, ...])`` so the view
  only has to translate ``message_key`` rows;
* "no active profile" is a ``UiError(code="PROFILE_REQUIRED")`` issue, not an
  exception escaping into Qt.

The controller does not hold a widget, does not format a string and never reads
the database itself: the profile is resolved through ``CatalogService``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from PySide6.QtCore import Signal

from ...application.entry_service import EntryService
from ...domain.models import EntryOrigin, EntryStatus, MapEntry
from .base import ControllerBase, UiError


class _Unset:
    """Sentinel for ``update_entry`` (``None`` is a meaningful value)."""

    __slots__ = ()

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        return "UNSET"


UNSET_FIELD = _Unset()


@dataclass(frozen=True, slots=True)
class EntryFilter:
    """What the ledger currently shows (search text + status/sync filters)."""

    status: EntryStatus | None = None
    sync: bool | None = None
    search: str = ""
    limit: int = 500
    offset: int = 0


class EntriesController(ControllerBase):
    """CRUD/import/export bridge between the Entries page and the use cases."""

    #: ``list[MapEntry]`` -- the authoritative ledger for the current filter.
    entriesChanged = Signal(object)
    #: ``ImportReport`` -- one import finished (counts + issues).
    imported = Signal(object)
    #: ``ExportReport`` -- one export finished (path/sha256/entries).
    exported = Signal(object)
    #: ``MapEntry`` -- one row was created/updated (dialog can close on it).
    entrySaved = Signal(object)
    #: ``tuple[int, ...]`` -- entries deleted in one batch.
    deleted = Signal(object)
    #: ``FileProbe`` -- ``(size, sha256)`` of a probed local file.
    probed = Signal(object)
    #: ``ClearReport`` -- the active profile's workspace was cleared.
    workspaceCleared = Signal(object)

    def __init__(
        self,
        entry_service: EntryService,
        catalog_service: Any,
        import_service: Any | None = None,
        export_service: Any | None = None,
        translator: object | None = None,
        runner: Any | None = None,
        parent: Any | None = None,
        *,
        profile_id: int | None = None,
    ) -> None:
        super().__init__(translator, runner, parent)
        self._entries = entry_service
        self._catalog = catalog_service
        self._import = import_service
        self._export = export_service
        self._profile_id = profile_id
        self._filter = EntryFilter()
        self._refresh_serial = 0

    # -- state -------------------------------------------------------------
    @property
    def profile_id(self) -> int | None:
        """Explicitly pinned profile (``None`` = follow the active profile)."""
        return self._profile_id

    @property
    def filter(self) -> EntryFilter:
        return self._filter

    def set_profile(self, profile_id: int | None) -> None:
        """Pin (or unpin with ``None``) the profile and reload the ledger."""
        self._profile_id = None if profile_id is None else int(profile_id)
        self.refresh()

    def set_filter(self, entry_filter: EntryFilter) -> None:
        self._filter = entry_filter
        self.refresh()

    # -- profile resolution (always inside the worker) ---------------------
    def _active_profile_id(self) -> int | None:
        if self._profile_id is not None:
            return int(self._profile_id)
        profile = self._catalog.active_profile()
        if profile is None or profile.id is None:
            return None
        return int(profile.id)

    def _require_profile_id(self) -> int:
        profile_id = self._active_profile_id()
        if profile_id is None:
            raise UiError("no active bucket profile", code="PROFILE_REQUIRED")
        return profile_id

    # -- ledger ------------------------------------------------------------
    def load(self) -> None:
        """Reload with the current filter (alias kept for the page contract)."""
        self.refresh()

    def refresh(self, entry_filter: EntryFilter | None = None) -> None:
        """Re-read the ledger for the current filter (serial-guarded)."""
        if entry_filter is not None:
            self._filter = entry_filter
        current = self._filter
        self._refresh_serial += 1
        token = self._refresh_serial

        def work() -> tuple[int, int | None, list[MapEntry]]:
            profile_id = self._active_profile_id()
            if profile_id is None:
                return token, None, []
            rows = self._entries.list_entries(
                profile_id,
                status=current.status,
                sync=current.sync,
                search=current.search or None,
                limit=current.limit,
                offset=current.offset,
            )
            return token, profile_id, list(rows)

        self._submit(work, on_done=self._on_refreshed)

    def _on_refreshed(self, payload: tuple[int, int | None, list[MapEntry]]) -> None:
        token, _profile_id, rows = payload
        if token != self._refresh_serial:
            return  # a newer filter/refresh already answered
        self.entriesChanged.emit(list(rows))

    # -- commands ----------------------------------------------------------
    def create_entry(
        self,
        key: str,
        dest: str | None = None,
        sync: bool = True,
        local_path: str | None = None,
        *,
        sha256: str | None = None,
        size: int | None = None,
    ) -> None:
        """Validate + insert one manual entry; probes ``local_path`` when needed."""

        def work() -> MapEntry:
            profile_id = self._require_profile_id()
            measured_size = size
            measured_sha = sha256
            if local_path and (measured_sha is None or measured_size is None):
                probe = self._entries.probe_file(local_path)
                measured_size = probe.size
                measured_sha = probe.sha256
            return self._entries.create_entry(
                profile_id,
                key,
                dest=dest,
                sync=sync,
                sha256=measured_sha,
                local_path=local_path,
                size=measured_size,
                origin=EntryOrigin.MANUAL,
            )

        self._submit(work, on_done=self._on_entry_saved)

    def update_entry(
        self,
        entry_id: int,
        *,
        key: object = UNSET_FIELD,
        dest: object = UNSET_FIELD,
        sync: object = UNSET_FIELD,
        sha256: object = UNSET_FIELD,
        expected_revision: int | None = None,
    ) -> None:
        """Update the fields that were passed; ``UNSET_FIELD`` means unchanged."""
        fields: dict[str, object] = {}
        for name, value in (
            ("key", key),
            ("dest", dest),
            ("sync", sync),
            ("sha256", sha256),
        ):
            if value is not UNSET_FIELD:
                fields[name] = value

        def work() -> MapEntry:
            return self._entries.update_entry(
                int(entry_id), expected_revision=expected_revision, **fields
            )

        self._submit(work, on_done=self._on_entry_saved)

    def set_sync(
        self,
        entry_id: int,
        enabled: bool,
        *,
        expected_revision: int | None = None,
    ) -> None:
        """Toggle the SYNC checkbox through the domain state machine."""

        def work() -> MapEntry:
            return self._entries.set_sync(
                int(entry_id), bool(enabled), expected_revision=expected_revision
            )

        self._submit(work, on_done=self._on_entry_saved)

    def attach_local_file(
        self,
        entry_id: int,
        path: str,
        *,
        expected_revision: int | None = None,
    ) -> None:
        """Bind a local file to an imported entry (probe happens in the worker)."""

        def work() -> MapEntry:
            return self._entries.attach_local_file(
                int(entry_id), path, expected_revision=expected_revision
            )

        self._submit(work, on_done=self._on_entry_saved)

    def clear_workspace(self, profile_id: int | None = None) -> None:
        """Delete the profile's entries/sessions off the GUI thread.

        The settings page asks for confirmation; this method only performs the
        use-case call and emits when it committed.
        """
        target = profile_id if profile_id is not None else self._active_profile_id()
        if target is None:
            self.errorOccurred.emit(())
            return

        def work():
            return self._entries.clear_workspace(int(target))

        self._submit(work, on_done=self.workspaceCleared.emit)

    def delete_entries(self, ids: Sequence[int]) -> None:
        """Delete the selected rows one by one (no unchecked bulk delete)."""
        entry_ids = tuple(int(entry_id) for entry_id in ids)
        if not entry_ids:
            return

        def work() -> tuple[int, ...]:
            for entry_id in entry_ids:
                self._entries.delete_entry(entry_id)
            return entry_ids

        self._submit(work, on_done=self._on_deleted)

    # -- files -------------------------------------------------------------
    def probe_file(self, path: str) -> None:
        """Measure ``(size, sha256)`` off the GUI thread (dialog uses this)."""

        def work() -> Any:
            return self._entries.probe_file(path)

        self._submit(work, on_done=self.probed.emit)

    # -- import / export ---------------------------------------------------
    def import_map(self, path: str) -> None:
        """Import one ``sync_map.toml`` (all-or-nothing, see ImportService)."""
        if self._import is None:  # pragma: no cover - composition guard
            self._emit_error(UiError("import unavailable", code="IMPORT_UNAVAILABLE"))
            return

        def work() -> Any:
            profile_id = self._require_profile_id()
            return self._import.import_sync_map(profile_id, path)

        self._submit(work, on_done=self._on_imported)

    def export_map(self, path: str) -> None:
        """Export the sync map through the §4.6 gate."""
        if self._export is None:  # pragma: no cover - composition guard
            self._emit_error(UiError("export unavailable", code="EXPORT_UNAVAILABLE"))
            return

        def work() -> Any:
            profile_id = self._require_profile_id()
            return self._export.export(profile_id, path)

        self._submit(work, on_done=self._on_exported)

    # -- settle handlers ---------------------------------------------------
    def _on_entry_saved(self, entry: MapEntry) -> None:
        self.entrySaved.emit(entry)
        self.refresh()

    def _on_deleted(self, ids: tuple[int, ...]) -> None:
        self.deleted.emit(ids)
        self.refresh()

    def _on_imported(self, report: Any) -> None:
        self.imported.emit(report)
        self.refresh()

    def _on_exported(self, report: Any) -> None:
        self.exported.emit(report)
        self.refresh()


__all__ = ["EntriesController", "EntryFilter", "UNSET_FIELD"]
