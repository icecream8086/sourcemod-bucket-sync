"""Publish batches: deterministic plan, batch selection and engine orchestration.

Responsibilities (UPLOAD-PIPELINE section 3, ARCHITECTURE section 5.2):

* select the batch -- only ``draft`` and ``failed`` entries are upload
  candidates; ``sync = false`` entries are excluded, never uploaded;
* build a deterministic :class:`PublishPlan` (items sorted by
  ``(effective_dest, key)``), with totals and every blocking issue gathered
  before a single byte is sent;
* skip an object when the ``objects`` cache row proves the same content is
  already there (``size``/``sha256`` match, ``drift = clean``);
* group entries that share a ``(profile, key)`` into one :class:`UploadJob`
  and enforce one running job per key (``UPLOAD_IN_PROGRESS``);
* drive ``UploadEngine.run`` for every upload item; an auth/bucket failure is
  fatal for the batch, other job failures let the rest of the batch continue;
* expose a narrow job snapshot (``job_views``) and per-job
  ``pause``/``resume``/``cancel_job`` controls that only set engine flags --
  no blocking wait ever runs on T-main.

Zero Qt, zero SDK; everything is injected (Clock, EventBus, CatalogStore,
ConfigStore, UploadEngine, JobRegistry).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Mapping, Sequence

from ..domain.dest import resolve_dest
from ..domain.errors import ConflictError, ValidationFailure
from ..domain.models import (
    DriftState,
    EntryStatus,
    MapEntry,
    ObjectRecord,
    ObjectState,
    PlanAction,
    PlanItem,
    PublishPlan,
    Severity,
    ValidationIssue,
)
from ..domain.part_plan import MAX_OBJECT_SIZE, plan_for_size
from ..domain.validation import find_dest_conflicts, make_issue, validate_entry
from ..ports.catalog import CatalogStore
from ..ports.clock import Clock
from ..ports.events import EventBus
from ..ports.settings import ConfigStore
from .jobs import JobRegistry, UploadJob, UploadState
from .publish_session import UploadJobView
from .upload_engine import UploadEngine, UploadPlanError

#: Error codes that stop the whole batch (UPLOAD-PIPELINE section 7).
FATAL_BATCH_CODES = frozenset({"CRED_INVALID", "UPLOAD_BUCKET_MISSING"})


@dataclass(frozen=True, slots=True)
class PublishResult:
    """Outcome of one publish command (jobs in execution order)."""

    plan: PublishPlan
    jobs: tuple[UploadJob, ...] = ()
    canceled: bool = False

    @property
    def failed(self) -> tuple[UploadJob, ...]:
        return tuple(job for job in self.jobs if job.state is UploadState.FAILED)


class PublishService:
    """Plan-then-execute publish use case."""

    def __init__(
        self,
        *,
        catalog: CatalogStore,
        config: ConfigStore,
        clock: Clock,
        engine: UploadEngine,
        registry: JobRegistry | None = None,
        bus: EventBus | None = None,
        filename_encoding: str = "url",
    ) -> None:
        self._catalog = catalog
        self._config = config
        self._clock = clock
        self._engine = engine
        self._registry = registry or engine.registry
        self._bus = bus
        self._filename_encoding = filename_encoding

    # -- entry selection ----------------------------------------------
    def batch_entries(
        self,
        profile_id: int,
        entry_ids: Sequence[int] | None = None,
    ) -> tuple[MapEntry, ...]:
        """Entries eligible for an upload batch (``draft`` + ``failed``)."""
        entries = self._all_entries(profile_id)
        wanted = set(entry_ids) if entry_ids else None
        return tuple(
            entry
            for entry in entries
            if entry.status in (EntryStatus.DRAFT, EntryStatus.FAILED)
            and (wanted is None or entry.id in wanted)
        )

    def _all_entries(self, profile_id: int) -> tuple[MapEntry, ...]:
        with self._catalog.read() as session:
            entries = list(session.entries.list(profile_id, limit=1_000_000))
        return tuple(sorted(entries, key=lambda entry: (entry.id if entry.id is not None else 0)))

    # -- planning ------------------------------------------------------
    def plan(
        self,
        profile_id: int,
        entry_ids: Sequence[int] | None = None,
    ) -> PublishPlan:
        """Build the deterministic plan without touching the network."""
        entries = self._all_entries(profile_id)
        wanted = set(entry_ids) if entry_ids else None
        batch = [
            entry
            for entry in entries
            if entry.status in (EntryStatus.DRAFT, EntryStatus.FAILED)
            and (wanted is None or entry.id in wanted)
        ]
        settings = self._config.load().upload
        issues: list[ValidationIssue] = []
        items: list[PlanItem] = []
        upload_count = skip_count = excluded_count = 0
        total_bytes = 0
        unknown_size_count = 0
        class_a_total = 0

        for entry in batch:
            issues.extend(validate_entry(entry.key, entry.dest, entry.sync, entry.sha256))
        issues.extend(find_dest_conflicts(entries, filename_encoding=self._filename_encoding))

        groups: dict[str, list[MapEntry]] = {}
        for entry in batch:
            groups.setdefault(entry.key, []).append(entry)

        for key, group in groups.items():
            primary = group[0]
            entry_ids_group = tuple(int(entry.id) for entry in group if entry.id is not None)
            dest, dest_issues = resolve_dest(
                primary.dest, key, filename_encoding=self._filename_encoding
            )
            issues.extend(dest_issues)
            sync_enabled = any(entry.sync for entry in group)
            metadata_issue = self._group_metadata_issue(group)
            if metadata_issue is not None:
                issues.append(metadata_issue)

            size, sha256 = self._group_content(group)
            local_path = next(
                (entry.local_path for entry in group if entry.local_path), None
            )
            action = PlanAction.UPLOAD
            reasons: list[str] = []
            parts = 0
            class_a = 0

            if not sync_enabled:
                action = PlanAction.EXCLUDED
                reasons.append("sync_disabled")
                excluded_count += 1
                if size is None:
                    unknown_size_count += 1
            else:
                if local_path is None:
                    issues.append(
                        make_issue(
                            "ENTRY_LOCAL_FILE_MISSING",
                            field="local_path",
                            params={"key": key},
                        )
                    )
                else:
                    stat_size, stat_issue = self._stat_local(primary, local_path)
                    if stat_issue is not None:
                        issues.append(stat_issue)
                    if stat_size is not None:
                        size = stat_size
                if size is None:
                    unknown_size_count += 1
                    upload_count += 1
                elif size == 0:
                    issues.append(
                        make_issue(
                            "UPLOAD_EMPTY_FILE", field="size", params={"key": key}
                        )
                    )
                    upload_count += 1
                    class_a = 1
                elif size > MAX_OBJECT_SIZE:
                    issues.append(
                        make_issue(
                            "UPLOAD_ENTITY_TOO_LARGE",
                            params={"size": size, "limit": MAX_OBJECT_SIZE},
                        )
                    )
                    upload_count += 1
                else:
                    part_plan = plan_for_size(
                        size, settings.part_size, settings.single_put_threshold
                    )
                    if not part_plan.ok:
                        issues.extend(part_plan.issues)
                        upload_count += 1
                    else:
                        parts = part_plan.part_count
                        class_a = part_plan.estimated_class_a
                        if self._is_cached(profile_id, key, size, sha256, local_path):
                            action = PlanAction.SKIP_CACHED
                            reasons.append("objects_cached")
                            skip_count += 1
                        else:
                            upload_count += 1
                            total_bytes += size
                            class_a_total += class_a

            items.append(
                PlanItem(
                    entry_id=int(primary.id) if primary.id is not None else 0,
                    entry_ids=entry_ids_group,
                    key=key,
                    dest=dest,
                    action=action,
                    size=size,
                    sha256=sha256,
                    parts=parts,
                    class_a_estimate=class_a,
                    reasons=tuple(reasons),
                )
            )

        items.sort(key=lambda item: (item.dest, item.key))
        issues.sort(
            key=lambda issue: (
                issue.field or "",
                issue.code,
                tuple(sorted((str(k), str(v)) for k, v in issue.params.items())),
            )
        )
        totals: Mapping[str, int] = {
            "entry_count": len(batch),
            "upload_count": upload_count,
            "skip_count": skip_count,
            "excluded_count": excluded_count,
            "total_bytes": total_bytes,
            "unknown_size_count": unknown_size_count,
            "class_a_estimate": class_a_total,
        }
        blocking = any(issue.severity is Severity.ERROR for issue in issues)
        return PublishPlan(
            profile_id=profile_id,
            items=tuple(items),
            totals=totals,
            issues=tuple(issues),
            blocking=blocking,
        )

    def _group_metadata_issue(self, group: Sequence[MapEntry]) -> ValidationIssue | None:
        sizes = {entry.size for entry in group if entry.size is not None}
        hashes = {entry.sha256 for entry in group if entry.sha256}
        if len(sizes) > 1:
            ordered = sorted(sizes)
            return make_issue(
                "ENTRY_LOCAL_FILE_CHANGED",
                severity=Severity.ERROR,
                field="size",
                params={"old_size": ordered[0], "new_size": ordered[-1]},
            )
        if len(hashes) > 1:
            return make_issue(
                "ENTRY_LOCAL_FILE_CHANGED",
                severity=Severity.ERROR,
                field="sha256",
                params={"count": len(hashes)},
            )
        return None

    @staticmethod
    def _group_content(group: Sequence[MapEntry]) -> tuple[int | None, str | None]:
        size = next((entry.size for entry in group if entry.size is not None), None)
        sha256 = next((entry.sha256 for entry in group if entry.sha256), None)
        return size, sha256

    def _stat_local(
        self, entry: MapEntry, local_path: str
    ) -> tuple[int | None, ValidationIssue | None]:
        try:
            stat = os.stat(local_path)
        except OSError:
            return None, make_issue(
                "ENTRY_LOCAL_FILE_MISSING",
                field="local_path",
                params={
                    "key": entry.key,
                    "basename": local_path.replace("\\", "/").rsplit("/", 1)[-1],
                },
            )
        if not os.path.isfile(local_path):
            return None, make_issue(
                "ENTRY_LOCAL_FILE_MISSING",
                field="local_path",
                params={
                    "key": entry.key,
                    "basename": local_path.replace("\\", "/").rsplit("/", 1)[-1],
                },
            )
        size = int(stat.st_size)
        if entry.size is not None and entry.size != size:
            return size, make_issue(
                "ENTRY_LOCAL_FILE_CHANGED",
                severity=Severity.INFO,
                field="size",
                params={"old_size": entry.size, "new_size": size},
            )
        return size, None

    def _is_cached(
        self,
        profile_id: int,
        key: str,
        size: int,
        sha256: str | None,
        local_path: str | None,
    ) -> bool:
        if local_path is None or sha256 is None:
            return False
        with self._catalog.read() as session:
            record: ObjectRecord | None = session.objects.get(profile_id, key)
        if record is None:
            return False
        if record.state is not ObjectState.UPLOADED or record.drift is not DriftState.CLEAN:
            return False
        if record.size != size:
            return False
        if record.checksum_level.value == "full_object":
            return record.checksum_sha256 == sha256
        if record.checksum_level.value in ("composite", "local_only"):
            # The server-side value is a composite of part digests (or missing),
            # never the whole-file SHA-256, so size+clean drift is the strongest
            # local evidence available -- documented in the report.
            return record.size == size
        return False

    # -- job control / snapshot ---------------------------------------
    def jobs(self) -> tuple[UploadJob, ...]:
        """Read-only snapshot of every live job (registry order).

        Each item is a ``dataclasses.replace`` copy taken under the job's lock,
        so callers on the GUI thread can read counters while the engine mutates
        the live objects in a worker thread.
        """
        snapshots: list[UploadJob] = []
        for job in self._registry.jobs():
            snapshot = self._registry.snapshot(job.id)
            if snapshot is not None:
                snapshots.append(snapshot)
        return tuple(snapshots)

    def job_views(self) -> tuple[UploadJobView, ...]:
        """Narrow ``UploadJobView`` projection of :meth:`jobs` (view-safe)."""
        return tuple(
            UploadJobView(
                job_id=job.id,
                key=job.key,
                state=job.state,
                uploaded_bytes=int(job.uploaded_bytes),
                size=int(job.size),
                error_code=job.error.code if job.error is not None else None,
                checksum_level=str(job.checksum_level or "none"),
                mode=str(job.plan.mode) if job.plan is not None else "",
            )
            for job in self.jobs()
        )

    def pause(self, job_id: str) -> None:
        """Ask one job to stop scheduling new parts (never blocks)."""
        self._engine.pause(job_id)

    def resume(self, job_id: str) -> None:
        """Clear one job's pause flag (never blocks, keeps the breakpoint)."""
        self._engine.resume(job_id)

    def cancel_job(self, job_id: str) -> None:
        """Ask one job to stop, keeping its durable breakpoint (never blocks)."""
        self._engine.cancel(job_id)

    # -- execution -----------------------------------------------------
    def start(
        self,
        profile_id: int,
        entry_ids: Sequence[int] | None = None,
    ) -> PublishResult:
        """Run one publish batch; blocking issues raise before any upload."""
        # A reused service must not carry the previous batch's terminal rows
        # into this batch's ``job_views()``, and any pending object from a
        # killed process is normalized before planning.
        self._registry.clear_terminal()
        self._engine.recover_interrupted(profile_id)
        plan = self.plan(profile_id, entry_ids)
        if plan.blocking:
            raise ValidationFailure(plan.issues)
        upload_items = [item for item in plan.items if item.action is PlanAction.UPLOAD]
        for item in upload_items:
            self._registry.assert_not_running(
                profile_id, item.key, entry_ids=item.entry_ids
            )
        self._engine.expire_stale_sessions(profile_id)
        paths = self._paths_by_key(profile_id)
        jobs: list[UploadJob] = []
        canceled = False
        for item in upload_items:
            if item.sha256 is None and item.size is None:
                continue
            path = paths.get(item.key)
            if path is None:
                continue
            try:
                job = self._engine.plan(
                    path,
                    profile_id=profile_id,
                    key=item.key,
                    entry_ids=item.entry_ids,
                )
            except UploadPlanError as exc:
                issue = make_issue(
                    exc.code,
                    params=dict(getattr(exc, "params", {}) or {}),
                )
                raise ValidationFailure((issue,)) from None
            job.mark_queued()
            try:
                self._engine.run(job)
            except ConflictError:
                raise
            jobs.append(job)
            if job.state is UploadState.CANCELED:
                canceled = True
                break
            if (
                job.state is UploadState.FAILED
                and job.error is not None
                and job.error.code in FATAL_BATCH_CODES
            ):
                break
        return PublishResult(plan=plan, jobs=tuple(jobs), canceled=canceled)

    def _paths_by_key(self, profile_id: int) -> dict[str, str]:
        paths: dict[str, str] = {}
        for entry in self._all_entries(profile_id):
            if entry.local_path and entry.key not in paths:
                paths[entry.key] = entry.local_path
        return paths


__all__ = ["FATAL_BATCH_CODES", "PublishResult", "PublishService"]
