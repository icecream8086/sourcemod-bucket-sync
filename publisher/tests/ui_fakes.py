"""Controller fakes and entity factories for the UI-layer tests.

The controllers under test are real (``ui/controllers/*``) unless a test only
exercises a *view* or a *dialog*; those get the light ``QObject`` fakes here so
the widget contract can be asserted without any service, database or thread.

Pure test code: Qt signals only, no widgets, no I/O.
"""

from __future__ import annotations

from typing import Any, Iterable

from PySide6.QtCore import QObject, Signal

from bucket_publisher.domain.models import EntryStatus, MapEntry
from bucket_publisher.ui.i18n.translator import Translator


def translator(language: str = "zh-CN") -> Translator:
    """A real Translator over the packaged locale packs (missing keys fall back)."""
    return Translator(language=language)


def make_entry(
    entry_id: int | None = 1,
    key: str = "maps/example.bsp",
    *,
    profile_id: int = 1,
    dest: str | None = None,
    sync: bool = True,
    sha256: str | None = "a" * 64,
    size: int | None = 13_002_342,
    status: EntryStatus = EntryStatus.DRAFT,
    revision: int = 1,
) -> MapEntry:
    """One ``MapEntry`` row with predictable display values."""
    return MapEntry(
        profile_id=profile_id,
        key=key,
        dest=dest,
        sync=sync,
        sha256=sha256,
        size=size,
        status=status,
        revision=revision,
        id=entry_id,
    )


class _RecordingController(QObject):
    """Shared call recording for the view/dialog fakes."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _record(self, call_name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((call_name, args, kwargs))

    def calls_named(self, call_name: str) -> list[tuple[str, tuple[Any, ...], dict[str, Any]]]:
        return [call for call in self.calls if call[0] == call_name]

    def names(self) -> list[str]:
        return [call[0] for call in self.calls]


class FakeEntriesController(_RecordingController):
    """Signal-compatible stand-in for ``EntriesController`` (view/dialog tests)."""

    entriesChanged = Signal(object)
    errorOccurred = Signal(object)
    imported = Signal(object)
    exported = Signal(object)
    entrySaved = Signal(object)
    deleted = Signal(object)
    probed = Signal(object)
    busyChanged = Signal(bool)

    def refresh(self, entry_filter: object | None = None) -> None:
        self._record("refresh", entry_filter)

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
        self._record(
            "create_entry",
            key,
            dest,
            sync,
            local_path,
            sha256=sha256,
            size=size,
        )

    def update_entry(self, entry_id: int, **kwargs: Any) -> None:
        self._record("update_entry", entry_id, **kwargs)

    def set_sync(self, entry_id: int, enabled: bool, **kwargs: Any) -> None:
        self._record("set_sync", entry_id, enabled, **kwargs)

    def delete_entries(self, ids: Iterable[int]) -> None:
        self._record("delete_entries", list(ids))

    def import_map(self, path: str) -> None:
        self._record("import_map", path)

    def export_map(self, path: str) -> None:
        self._record("export_map", path)

    def probe_file(self, path: str) -> None:
        self._record("probe_file", path)

    def attach_local_file(self, entry_id: int, path: str, **kwargs: Any) -> None:
        self._record("attach_local_file", entry_id, path, **kwargs)


class FakeSourcesController(_RecordingController):
    """Signal-compatible stand-in for ``SourcesController`` (view tests)."""

    profilesChanged = Signal(object)
    errorOccurred = Signal(object)
    profileSaved = Signal(object)
    profileDeleted = Signal(int)
    activeChanged = Signal(object)
    busyChanged = Signal(bool)

    def refresh(self) -> None:
        self._record("refresh")

    def create_profile(
        self,
        name: str,
        endpoint: str,
        bucket: str,
        region: str,
        *,
        path_style: bool = True,
    ) -> None:
        self._record("create_profile", name, endpoint, bucket, region, path_style=path_style)

    def update_profile(self, profile_id: int, **kwargs: Any) -> None:
        self._record("update_profile", profile_id, **kwargs)

    def delete_profile(self, profile_id: int) -> None:
        self._record("delete_profile", profile_id)

    def set_active(self, profile_id: int | None) -> None:
        self._record("set_active", profile_id)


__all__ = [
    "FakeEntriesController",
    "FakeSourcesController",
    "make_entry",
    "translator",
]
