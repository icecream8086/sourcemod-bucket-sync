"""publisher GUI example: entries/bucket CRUD, upload FSM, and an entry FSM."""

from __future__ import annotations

from dataclasses import dataclass

from gui_recon import (
    action,
    capability,
    crud,
    entity,
    fsm,
    link,
    screen,
    transition,
)


@entity("MapEntry", table="entries", description="A row of the sync map ledger")
@dataclass
class MapEntry:
    entry_id: int
    key: str
    dest: str | None = None
    status: str = "draft"


@entity("BucketProfile", table="profiles", description="S3-compatible bucket profile")
@dataclass
class BucketProfile:
    profile_id: int
    name: str
    endpoint: str


@crud(entity="MapEntry", op="C")
def create_entry(key: str, dest: str | None = None) -> MapEntry:
    return MapEntry(entry_id=0, key=key, dest=dest)


@crud(entity="MapEntry", op="R")
def read_entries() -> list[MapEntry]:
    return []


@crud(entity="MapEntry", op="U")
def update_entry(entry: MapEntry, **changes: object) -> MapEntry:
    return entry


@crud(entity="MapEntry", op="D")
def delete_entry(entry_id: int) -> None:
    return None


@crud(entity="BucketProfile", op="C")
def create_profile(name: str, endpoint: str) -> BucketProfile:
    return BucketProfile(profile_id=0, name=name, endpoint=endpoint)


@crud(entity="BucketProfile", op="R")
def read_profiles() -> list[BucketProfile]:
    return []


@crud(entity="BucketProfile", op="U")
def update_profile(profile: BucketProfile, **changes: object) -> BucketProfile:
    return profile


@crud(entity="BucketProfile", op="D")
def delete_profile(profile_id: int) -> None:
    return None


@screen("entries", title="Entries")
class EntriesView:
    @action("entries.create", component="entries", entity="MapEntry", op="C")
    def on_create(self) -> None:
        ...

    @action("entries.update", component="entries", entity="MapEntry", op="U")
    def on_update(self) -> None:
        ...

    @action("entries.delete", component="entries", entity="MapEntry", op="D")
    def on_delete(self) -> None:
        ...

    @action("entries.mark_uploaded", component="entries", entity="MapEntry", op="U")
    def on_mark_uploaded(self) -> None:
        ...


@screen("upload", title="Upload")
class UploadView:
    @action("upload.start", component="upload")
    def on_start(self) -> None:
        ...


@fsm(
    "upload",
    initial="idle",
    states=["idle", "uploading", "paused", "completed", "failed"],
    terminal=["completed", "failed"],
    description="Transport progress of one upload job",
)
class UploadFsm:
    @transition("start", src="idle", dst="uploading", action="upload.start")
    def start(self) -> None:
        ...

    @transition("pause", src="uploading", dst="paused")
    def pause(self) -> None:
        ...

    @transition("resume", src="paused", dst="uploading")
    def resume(self) -> None:
        ...

    @transition("completed", src="uploading", dst="completed")
    def completed(self) -> None:
        ...

    @transition("failed", src="uploading", dst="failed")
    def failed(self) -> None:
        ...


@fsm(
    "entry_lifecycle",
    initial="draft",
    states=["draft", "uploaded", "failed", "disabled"],
    terminal=["disabled"],
    description="Whether an entry may enter sync_map.toml",
)
class EntryLifecycleFsm:
    @transition("mark_uploaded", src="draft", dst="uploaded", action="entries.mark_uploaded")
    def mark_uploaded(self) -> None:
        ...

    @transition("fail", src="draft", dst="failed", action="entries.update")
    def fail(self) -> None:
        ...

    @transition("retry", src="failed", dst="draft")
    def retry(self) -> None:
        ...

    @transition("disable", src="draft", dst="disabled")
    def disable(self) -> None:
        ...

    @transition("disable_uploaded", src="uploaded", dst="disabled")
    def disable_uploaded(self) -> None:
        ...


@link(
    src="upload.completed",
    dst="entry_lifecycle.mark_uploaded",
    description="A finished upload marks the entry as uploaded",
)
def upload_completes_entry() -> None:
    ...


@capability(
    "entry-crud",
    provides=["MapEntry:C", "MapEntry:R", "MapEntry:U", "MapEntry:D"],
)
def entry_crud_capability() -> None:
    ...


@capability(
    "bucket-crud",
    provides=["BucketProfile:C", "BucketProfile:R", "BucketProfile:U", "BucketProfile:D"],
)
def bucket_crud_capability() -> None:
    ...
