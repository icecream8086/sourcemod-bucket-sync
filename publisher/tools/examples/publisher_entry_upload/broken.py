"""Deliberately broken example: every checker must fire.

Expected findings (stable codes, see README):
    NAME_DUPLICATE, CRUD_MISSING_OP, CRUD_WAIVED, CRUD_DUPLICATE_HANDLER,
    CRUD_SHARED_HANDLER, CRUD_ORPHAN_ACTION, NAME_BAD_ACTION,
    NAME_UNKNOWN_REF, NAME_SIMILAR, FSM_UNREACHABLE_STATE, FSM_DEAD_END,
    LINK_UNKNOWN_FSM, LINK_UNREACHABLE, REUSE_OVERLAP, REUSE_DUPLICATE.
"""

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


# --- duplicate entity declaration ------------------------------------------
@entity("MapEntry", table="entries")
@dataclass
class MapEntry:
    entry_id: int


@entity("MapEntry", table="entries")
@dataclass
class MapEntryAgain:
    entry_id: int


# --- incomplete CRUD --------------------------------------------------------
@entity("BucketProfile", table="profiles")
@dataclass
class BucketProfile:
    profile_id: int


@crud(entity="BucketProfile", op="C")
def create_profile(profile_id: int) -> BucketProfile:
    return BucketProfile(profile_id=profile_id)


@crud(entity="BucketProfile", op="D", waived_reason="profiles are archived, never deleted")
def delete_profile(profile_id: int) -> None:
    return None


# --- complete CRUD for MapEntry, but with a duplicate handler ---------------
@crud(entity="MapEntry", op="C")
def create_entry(entry_id: int) -> MapEntry:
    return MapEntry(entry_id=entry_id)


@crud(entity="MapEntry", op="C")
def create_entry_again(entry_id: int) -> MapEntry:
    return MapEntry(entry_id=entry_id)


@crud(entity="MapEntry", op="R")
@crud(entity="BucketProfile", op="R")
def read_shared(entry_id: int) -> object:
    return MapEntry(entry_id=entry_id)


@crud(entity="MapEntry", op="U")
def update_entry(entry: MapEntry) -> MapEntry:
    return entry


@crud(entity="MapEntry", op="D")
def delete_entry(entry_id: int) -> None:
    return None


# --- duplicate + similar component names -----------------------------------
@screen("settings")
class SettingsView:
    ...


@screen("settings")
class SettingsViewDuplicate:
    ...


@screen("settings2")
class SettingsView2:
    ...


# --- action naming / dangling references -----------------------------------
@action("broken_action", component="settings", entity="Ghost", op="C")
def bad_action() -> None:
    ...


# --- FSM with an unreachable state and a dead end --------------------------
@fsm(
    "upload_broken",
    initial="idle",
    states=["idle", "uploading", "completed", "archived"],
    terminal=["completed"],
)
class UploadBrokenFsm:
    @transition("start", src="idle", dst="uploading")
    def start(self) -> None:
        ...

    @transition("completed", src="uploading", dst="completed")
    def complete(self) -> None:
        ...


# --- target FSM whose events only exist on unreachable states --------------
@fsm(
    "entry_lifecycle",
    initial="draft",
    states=["draft", "uploaded", "orphaned", "archived"],
)
class EntryLifecycleFsm:
    @transition("mark_uploaded", src="draft", dst="uploaded")
    def mark_uploaded(self) -> None:
        ...

    @transition("archive", src="orphaned", dst="archived")
    def archive(self) -> None:
        ...


# --- broken links -----------------------------------------------------------
@link(src="upload_broken.completed", dst="entry_lifecycle.archive")
def link_to_unreachable_event() -> None:
    ...


@link(src="ghost_fsm.start", dst="entry_lifecycle.mark_uploaded")
def link_to_unknown_fsm() -> None:
    ...


# --- overlapping / duplicate capabilities ----------------------------------
@capability("entry-read", provides=["MapEntry:R"])
def entry_read_capability() -> None:
    ...


@capability("entry-read-write", provides=["MapEntry:R", "MapEntry:U"])
def entry_read_write_capability() -> None:
    ...


@capability("bucket-create-a", provides=["BucketProfile:C"])
def bucket_create_a() -> None:
    ...


@capability("bucket-create-b", provides=["BucketProfile:C"])
def bucket_create_b() -> None:
    ...
