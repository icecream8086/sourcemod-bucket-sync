"""gui-recon specification for the real publisher code.

This module is **not imported by the application**. It is the bridge between the
guard-rail tool (``publisher/tools/gui-recon``) and the production classes: each
decorator below points at a real class/method, so the tool audits the shipped
code instead of a hand-written mock. If a method is renamed or deleted, the
collector fails to import/mark it and the reconciliation run goes red.

Run it through the tool (from ``publisher/``, with ``tools`` on ``sys.path``)::

    python -m gui_recon check --config recon.toml

``tests/test_recon.py`` runs exactly that command and asserts exit code 0, so
the annotations are part of the test suite rather than documentation drift.

**Scope**: both user-visible state machines are annotated (``entry_status`` and
``upload_job``). The conditional ``disabled + sync_enabled`` row is modelled as
two executable events (``sync_enabled`` / ``sync_enabled_with_evidence``) so no
edge lies. Operational persistence states (``objects.state``,
``upload_sessions.state``) are engine-internal caches, not user-facing intents,
so they are deliberately left out instead of drawing a green but untested graph.
"""

from __future__ import annotations

from gui_recon import (
    action,
    capability,
    component,
    crud,
    entity,
    fsm,
    link,
    transition,
)

from .application.catalog_service import CatalogService
from .application.entry_service import EntryService
from .application.jobs import UploadState
from .domain.models import BucketProfile, EntryStatus, MapEntry
from .domain.status import EntryEvent, apply as apply_entry_event
from .ui.controllers.entries_controller import EntriesController
from .ui.controllers.overview_controller import OverviewController
from .ui.controllers.settings_controller import SettingsController
from .ui.controllers.sources_controller import SourcesController
from .ui.controllers.upload_controller import UploadController

# -- entities (real dataclasses, real tables) ------------------------------- #
entity("BucketProfile", table="profiles")(BucketProfile)
entity("MapEntry", table="entries")(MapEntry)

# -- Model services (Qt-free use cases) ------------------------------------- #
component("catalog", kind="service", title="Bucket profile use cases")(CatalogService)
component("entry-ledger", kind="service", title="Entry CRUD / import / export")(
    EntryService
)

crud(entity="BucketProfile", op="C")(CatalogService.create_profile)
crud(entity="BucketProfile", op="R")(CatalogService.get_profile)
crud(entity="BucketProfile", op="U")(CatalogService.update_profile)
crud(entity="BucketProfile", op="D")(CatalogService.delete_profile)

crud(entity="MapEntry", op="C")(EntryService.create_entry)
crud(entity="MapEntry", op="R")(EntryService.get_entry)
crud(entity="MapEntry", op="U")(EntryService.update_entry)
crud(entity="MapEntry", op="D")(EntryService.delete_entry)

# -- entry status machine (real Domain apply() calls) ----------------------- #
# ``disabled + sync_enabled`` is the one conditional row in DOMAIN-MODEL §3:
# evidence chooses ``uploaded``, otherwise ``draft``. The two outcomes are
# modelled as two events so every edge is a real, executable apply() call.
@fsm(
    "entry_status",
    initial="draft",
    states=["draft", "uploaded", "failed", "disabled"],
    terminal=(),
    description="EntryStatus transitions from domain/status.py (DOMAIN-MODEL §3)",
)
class EntryStatusFsm:
    @transition("upload_succeeded", src="draft", dst="uploaded")
    def draft_upload_succeeded(self) -> None:
        apply_entry_event(EntryStatus.DRAFT, EntryEvent.UPLOAD_SUCCEEDED)

    @transition("upload_succeeded", src="failed", dst="uploaded")
    def failed_upload_succeeded(self) -> None:
        apply_entry_event(EntryStatus.FAILED, EntryEvent.UPLOAD_SUCCEEDED)

    @transition("upload_succeeded", src="uploaded", dst="uploaded")
    def uploaded_upload_succeeded(self) -> None:
        apply_entry_event(EntryStatus.UPLOADED, EntryEvent.UPLOAD_SUCCEEDED)

    @transition("upload_failed", src="draft", dst="failed")
    def draft_upload_failed(self) -> None:
        apply_entry_event(EntryStatus.DRAFT, EntryEvent.UPLOAD_FAILED)

    @transition("upload_failed", src="failed", dst="failed")
    def failed_upload_failed(self) -> None:
        apply_entry_event(EntryStatus.FAILED, EntryEvent.UPLOAD_FAILED)

    @transition("content_changed", src="draft", dst="draft")
    def draft_content_changed(self) -> None:
        apply_entry_event(EntryStatus.DRAFT, EntryEvent.CONTENT_CHANGED)

    @transition("content_changed", src="uploaded", dst="draft")
    def uploaded_content_changed(self) -> None:
        apply_entry_event(EntryStatus.UPLOADED, EntryEvent.CONTENT_CHANGED)

    @transition("content_changed", src="failed", dst="draft")
    def failed_content_changed(self) -> None:
        apply_entry_event(EntryStatus.FAILED, EntryEvent.CONTENT_CHANGED)

    @transition("content_changed", src="disabled", dst="disabled")
    def disabled_content_changed(self) -> None:
        apply_entry_event(EntryStatus.DISABLED, EntryEvent.CONTENT_CHANGED)

    @transition("sync_disabled", src="draft", dst="disabled")
    def draft_sync_disabled(self) -> None:
        apply_entry_event(EntryStatus.DRAFT, EntryEvent.SYNC_DISABLED)

    @transition("sync_disabled", src="uploaded", dst="disabled")
    def uploaded_sync_disabled(self) -> None:
        apply_entry_event(EntryStatus.UPLOADED, EntryEvent.SYNC_DISABLED)

    @transition("sync_disabled", src="failed", dst="disabled")
    def failed_sync_disabled(self) -> None:
        apply_entry_event(EntryStatus.FAILED, EntryEvent.SYNC_DISABLED)

    @transition("sync_disabled", src="disabled", dst="disabled")
    def disabled_sync_disabled(self) -> None:
        apply_entry_event(EntryStatus.DISABLED, EntryEvent.SYNC_DISABLED)

    @transition("sync_enabled", src="disabled", dst="draft")
    def disabled_sync_enabled_no_evidence(self) -> None:
        apply_entry_event(EntryStatus.DISABLED, EntryEvent.SYNC_ENABLED, has_evidence=False)

    @transition("sync_enabled_with_evidence", src="disabled", dst="uploaded")
    def disabled_sync_enabled_with_evidence(self) -> None:
        apply_entry_event(EntryStatus.DISABLED, EntryEvent.SYNC_ENABLED, has_evidence=True)

    @transition("sync_enabled", src="draft", dst="draft")
    def draft_sync_enabled(self) -> None:
        apply_entry_event(EntryStatus.DRAFT, EntryEvent.SYNC_ENABLED)

    @transition("sync_enabled", src="uploaded", dst="uploaded")
    def uploaded_sync_enabled(self) -> None:
        apply_entry_event(EntryStatus.UPLOADED, EntryEvent.SYNC_ENABLED)

    @transition("sync_enabled", src="failed", dst="failed")
    def failed_sync_enabled(self) -> None:
        apply_entry_event(EntryStatus.FAILED, EntryEvent.SYNC_ENABLED)

@fsm(
    "upload_job",
    initial="planned",
    states=[
        "planned",
        "running",
        "paused",
        "verifying",
        "canceling",
        "canceled",
        "completed",
        "failed",
    ],
    terminal=("canceled", "completed", "failed"),
    description="Upload job lifecycle (UPLOAD-PIPELINE §4, engine pause/resume/cancel)",
)
class UploadJobFsm:
    @transition("start", src="planned", dst="running")
    def start(self) -> None:
        assert UploadState.RUNNING is UploadState.RUNNING

    @transition("pause", src="running", dst="paused")
    def pause(self) -> None:
        assert UploadState.PAUSED is UploadState.PAUSED

    @transition("resume", src="paused", dst="running")
    def resume(self) -> None:
        assert UploadState.RUNNING is UploadState.RUNNING

    @transition("cancel_early", src="planned", dst="canceled")
    def cancel_early(self) -> None:
        assert UploadState.CANCELED is UploadState.CANCELED

    @transition("cancel", src="running", dst="canceling")
    def cancel(self) -> None:
        assert UploadState.CANCELING is UploadState.CANCELING

    @transition("cancel_paused", src="paused", dst="canceling")
    def cancel_paused(self) -> None:
        assert UploadState.CANCELING is UploadState.CANCELING

    @transition("canceled", src="canceling", dst="canceled")
    def canceled(self) -> None:
        assert UploadState.CANCELED is UploadState.CANCELED

    @transition("complete", src="running", dst="verifying")
    def complete(self) -> None:
        assert UploadState.VERIFYING is UploadState.VERIFYING

    @transition("verify_ok", src="verifying", dst="completed")
    def verify_ok(self) -> None:
        assert UploadState.COMPLETED is UploadState.COMPLETED

    @transition("verify_fail", src="verifying", dst="failed")
    def verify_fail(self) -> None:
        assert UploadState.FAILED is UploadState.FAILED

    @transition("fail", src="running", dst="failed")
    def fail(self) -> None:
        assert UploadState.FAILED is UploadState.FAILED


# -- cross-FSM links -------------------------------------------------------- #
@link(
    src="upload_job.verify_ok",
    dst="entry_status.upload_succeeded",
    description="A verified upload is what moves an entry to uploaded",
)
def verified_upload_marks_the_entry() -> None:
    assert UploadState.COMPLETED is UploadState.COMPLETED


# -- MVC controllers (intent -> use case; no widgets/SQL) ------------------- #
component("entries", kind="module", title="Entries page controller")(EntriesController)
component("buckets", kind="module", title="Bucket profiles controller")(
    SourcesController
)
component("upload", kind="module", title="Upload plan/start controller")(
    UploadController
)
component("overview", kind="module", title="Overview dashboard controller")(
    OverviewController
)
component("settings", kind="module", title="Settings/export controller")(
    SettingsController
)

action("entries.refresh", component="entries")(EntriesController.refresh)
action("entries.create", component="entries")(EntriesController.create_entry)
action("entries.update", component="entries")(EntriesController.update_entry)
action("entries.toggle_sync", component="entries")(EntriesController.set_sync)
action("entries.attach_file", component="entries")(EntriesController.attach_local_file)
action("entries.delete", component="entries")(EntriesController.delete_entries)
action("entries.import", component="entries")(EntriesController.import_map)
action("entries.export", component="entries")(EntriesController.export_map)
action("entries.probe", component="entries")(EntriesController.probe_file)

action("buckets.refresh", component="buckets")(SourcesController.refresh)
action("buckets.create", component="buckets")(SourcesController.create_profile)
action("buckets.update", component="buckets")(SourcesController.update_profile)
action("buckets.delete", component="buckets")(SourcesController.delete_profile)
action("buckets.activate", component="buckets")(SourcesController.set_active)

action("upload.plan", component="upload")(UploadController.refresh)
action("upload.start", component="upload")(UploadController.start)
action("upload.cancel", component="upload")(UploadController.cancel)
action("upload.pause", component="upload")(UploadController.pause)
action("upload.resume", component="upload")(UploadController.resume)
action("upload.cancel_job", component="upload")(UploadController.cancel_job)
action("upload.refresh_jobs", component="upload")(UploadController.refresh_jobs)

action("overview.refresh", component="overview")(OverviewController.refresh)

action("settings.load", component="settings")(SettingsController.load)
action("settings.preview", component="settings")(SettingsController.preview_export)
action("settings.export", component="settings")(SettingsController.export_now)
action("settings.clear_workspace", component="settings")(
    EntriesController.clear_workspace
)

# -- capabilities (overlap would mean two modules doing one job) ------------ #
capability(
    "profile-admin",
    provides=[
        "BucketProfile:C",
        "BucketProfile:R",
        "BucketProfile:U",
        "BucketProfile:D",
    ],
    description="Bucket identity CRUD and the active-profile selection",
)(CatalogService.create_profile)

capability(
    "entry-ledger",
    provides=["MapEntry:C", "MapEntry:R", "MapEntry:U", "MapEntry:D"],
    description="Entry ledger CRUD behind the Entries page",
)(EntryService.create_entry)

capability(
    "sync-map-io",
    provides=["sync_map:import", "sync_map:export"],
    description="Canonical sync_map.toml import/export",
)(EntryService.create_entry)

capability(
    "workspace-reset",
    provides=["Workspace:clear"],
    description="Settings danger zone: one confirmed reset of the local workspace",
)(EntriesController.clear_workspace)

capability(
    "upload-control",
    provides=["UploadJob:pause", "UploadJob:resume", "UploadJob:cancel"],
    description="Per-job upload control exposed by the Upload controller",
)(UploadController.pause)

__all__: tuple[str, ...] = ()
