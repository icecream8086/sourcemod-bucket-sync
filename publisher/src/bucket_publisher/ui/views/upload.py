"""``UploadView``: the Upload page (UI-LAYER sections 2/4/5, task-9/design pass).

The page renders the controller's read-only snapshots and nothing else:

* the sheet head comes from :class:`PageBase`;
* the body is a field-operations sheet: a status stamp + action row, a stat-tile
  strip (to upload / cached / excluded / bytes), a segmented transfer-plan bar,
  the issue banner, one bordered job strip per planned upload (mono key, visible
  dest/parts meta, state pill, real byte counters, PAUSE/RESUME/CANCEL/DETAILS
  controls, thin state track), the result strip, and an empty state when there
  is nothing to publish;
* every button forwards *intent* (``controller.refresh()/start()/cancel()`` and
  the per-job ``pause()/resume()/cancel_job()``) and every rendering entry point
  is a slot on a controller signal;
* ``retranslate`` swaps text in place -- widgets are never rebuilt, so rows,
  focus and scroll position survive a language switch.

Honest progress
---------------
There is no truthful aggregate percentage while several jobs run at once, so the
page never invents one:

* the batch bar (``progress``) stays indeterminate (``setRange(0, 0)``) only
  while the batch is busy, exactly as before;
* the plan bar is a *composition* strip: one block per planned item, coloured by
  the plan's own action (upload / skip-cached / excluded), never a fake
  completion percentage;
* a job strip's thin track is indeterminate while that job is uploading and
  solid only for the real terminal states (done / failed / paused / canceled);
* per-row byte counters only ever show the engine's own ``JobProgress`` numbers
  (``uploaded / total``); before any frame arrives a row shows the planned file
  size only, which is real data from the plan.
"""

from __future__ import annotations

from typing import Any, Mapping

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ...application.jobs import UploadState
from ...domain.models import PlanAction, PublishPlan, ValidationIssue
from ..controllers.upload_controller import UploadController
from ..i18n.translator import Translator
from ..format import EM_DASH, format_bytes
from ..models.issues import issue_text
from ..components import Banner, StatTile, repolish as _repolish
from .base import PageBase

#: Job-level states as rendered in a row (stable code -> intl key + English).
_JOB_STATE_LABELS: Mapping[str, tuple[str, str]] = {
    "planned": ("upload.job.state.planned", "PLANNED"),
    "queued": ("upload.job.state.queued", "QUEUED"),
    "uploading": ("upload.job.state.uploading", "UPLOADING"),
    "verifying": ("upload.job.state.verifying", "VERIFYING"),
    "completed": ("upload.job.state.completed", "DONE"),
    "failed": ("upload.job.state.failed", "FAILED"),
    "canceled": ("upload.job.state.canceled", "CANCELED"),
    "paused": ("upload.job.state.paused", "PAUSED"),
    "canceling": ("upload.job.state.canceling", "CANCELING"),
}

#: ``UploadState`` -> the rendering code above (Model enum stays in the Model).
_JOB_STATE_CODES: Mapping[UploadState, str] = {
    UploadState.PLANNED: "planned",
    UploadState.QUEUED: "queued",
    UploadState.RUNNING: "uploading",
    UploadState.PAUSED: "paused",
    UploadState.VERIFYING: "verifying",
    UploadState.CANCELING: "canceling",
    UploadState.CANCELED: "canceled",
    UploadState.COMPLETED: "completed",
    UploadState.FAILED: "failed",
}

#: States whose thin per-row track is honest only as an indeterminate bar.
_BUSY_ROW_STATES = frozenset({"uploading", "verifying", "canceling"})

#: Per-job control enablement, derived only from the state we were told.
#: ``uploading`` is the only state where a pause can still take effect at a
#: part boundary; ``paused`` is the only resumable one; a cancel request is
#: accepted while the job still has parts to schedule (not during ``verifying``,
#: which only has 1-2 requests left and no part loop left to observe it).
_PAUSABLE_STATES = frozenset({"uploading"})
_RESUMABLE_STATES = frozenset({"paused"})
_CANCELABLE_STATES = frozenset({"planned", "queued", "uploading", "paused"})

#: Page-level status line (stable code -> intl key + English).
_STATE_LABELS: Mapping[str, tuple[str, str]] = {
    "ready": ("upload.state.ready", "READY"),
    "uploading": ("upload.state.uploading", "UPLOADING…"),
    "canceling": ("upload.state.canceling", "CANCELING…"),
    "finished": ("upload.state.finished", "FINISHED"),
    "failed": ("upload.state.failed", "FAILED"),
    "blocked": (
        "upload.plan.blocked",
        "Blocked: fix the issues below before publishing.",
    ),
}

#: UI-only issue codes whose sentence the view owns (locale packs may override).
_EXTRA_ISSUE_DEFAULTS: Mapping[str, tuple[str, str]] = {
    "UPLOAD_CANCEL_UNSUPPORTED": (
        "upload.err.cancel_unsupported",
        "This build cannot cancel a running upload yet.",
    ),
    "UPLOAD_CONTROL_UNSUPPORTED": (
        "upload.err.control_unsupported",
        "This build cannot pause, resume or cancel a single job yet.",
    ),
    "UPLOAD_JOB_UNKNOWN": (
        "upload.err.job_unknown",
        "That job already finished; refresh the plan.",
    ),
}

#: Plan-bar block order: planned uploads first, then cached, then excluded.
_PLAN_BAR_KINDS: tuple[tuple[str, PlanAction], ...] = (
    ("upload", PlanAction.UPLOAD),
    ("cached", PlanAction.SKIP_CACHED),
    ("excluded", PlanAction.EXCLUDED),
)

#: A plan bar with hundreds of blocks is noise (and slow); the rest is counted.
_MAX_PLAN_SEGMENTS = 32

_SIZE_UNITS: tuple[tuple[str, int], ...] = (
    ("GiB", 1024**3),
    ("MiB", 1024**2),
    ("KiB", 1024),
)


class UploadJobRow(QFrame):
    """One planned upload, rendered as a bordered field-sheet strip.

    Layout: ``U-01  maps/a.bsp  [STATE]  bytes`` on the top line, the resolved
    ``dest · parts`` meta underneath, a compact per-job control row
    (PAUSE / RESUME / CANCEL / DETAILS) and the thin state track along the
    bottom edge.  The widget stores only stable codes and raw numbers; the page
    translates the codes, so ``retranslate`` re-renders rows without rebuilding
    them.

    The control row is a pure intent surface: it emits ``pauseRequested`` /
    ``resumeRequested`` / ``cancelRequested`` with the *real* job id, and is
    enabled only from the last ``UploadJobView.state`` the page rendered -- a
    row created from a plan (no job id yet) has every control disabled.
    """

    pauseRequested = Signal(str)
    resumeRequested = Signal(str)
    cancelRequested = Signal(str)

    def __init__(self, key: str, parent: QWidget | None = None, *, index: int = 0) -> None:
        super().__init__(parent)
        self.setObjectName("uploadJobRow")
        self.key = key
        self.index = int(index)
        self.state_code = "queued"
        self.job_id = ""
        self.uploaded: int | None = None
        self.total: int | None = None
        self.checksum_level = ""
        self.error_code: str | None = None
        self.mode = ""
        self.detail: tuple[str, str, dict[str, Any]] | None = None
        self.setProperty("state", self.state_code)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        content = QWidget(self)
        content.setObjectName("uploadJobContent")
        content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = QVBoxLayout(content)
        row.setContentsMargins(12, 9, 12, 8)
        row.setSpacing(3)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.index_label = QLabel("", content)
        self.index_label.setObjectName("uploadJobIndex")
        self.key_label = QLabel(key, content)
        self.key_label.setObjectName("uploadJobKey")
        self.key_label.setMinimumWidth(0)
        self.key_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.state_label = QLabel(content)
        self.state_label.setObjectName("uploadJobState")
        self.state_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.state_label.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        self.bytes_label = QLabel(content)
        self.bytes_label.setObjectName("uploadJobBytes")
        self.bytes_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        top.addWidget(self.index_label, 0)
        top.addWidget(self.key_label, 1)
        top.addWidget(self.state_label, 0)
        top.addWidget(self.bytes_label, 0)
        row.addLayout(top)

        self.meta_label = QLabel(content)
        self.meta_label.setObjectName("uploadJobMeta")
        self.meta_label.setWordWrap(False)
        self.meta_label.setMinimumWidth(0)
        self.meta_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.meta_label.setVisible(False)
        row.addWidget(self.meta_label)

        # -- real per-job controls (intent only, state-driven) -------------
        controls = QHBoxLayout()
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(6)
        self.pause_button = QPushButton(content)
        self.pause_button.setObjectName("uploadJobPauseButton")
        self.resume_button = QPushButton(content)
        self.resume_button.setObjectName("uploadJobResumeButton")
        self.cancel_button = QPushButton(content)
        self.cancel_button.setObjectName("uploadJobCancelButton")
        self.details_button = QPushButton(content)
        self.details_button.setObjectName("uploadJobDetailsButton")
        self.details_button.setCheckable(True)
        for button in (
            self.pause_button,
            self.resume_button,
            self.cancel_button,
        ):
            button.setSizePolicy(
                QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
            )
            button.setEnabled(False)
        self.details_button.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        controls.addWidget(self.pause_button, 0)
        controls.addWidget(self.resume_button, 0)
        controls.addWidget(self.cancel_button, 0)
        controls.addStretch(1)
        controls.addWidget(self.details_button, 0)
        row.addLayout(controls)

        self.details_label = QLabel(content)
        self.details_label.setObjectName("uploadJobDetails")
        self.details_label.setWordWrap(True)
        self.details_label.setMinimumWidth(0)
        self.details_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        self.details_label.setVisible(False)
        row.addWidget(self.details_label)
        outer.addWidget(content)

        self.track = QProgressBar(self)
        self.track.setObjectName("uploadJobTrack")
        self.track.setTextVisible(False)
        self.track.setRange(0, 1)
        self.track.setValue(0)
        self.track.setFixedHeight(3)
        self.track.setProperty("state", self.state_code)
        outer.addWidget(self.track)

        self.pause_button.clicked.connect(
            lambda: self.pauseRequested.emit(self.job_id)
        )
        self.resume_button.clicked.connect(
            lambda: self.resumeRequested.emit(self.job_id)
        )
        self.cancel_button.clicked.connect(
            lambda: self.cancelRequested.emit(self.job_id)
        )
        self.details_button.toggled.connect(self._on_details_toggled)

    def set_index(self, index: int) -> None:
        """Renumber the ``U-01`` stamp (plan rebuilds keep DOM order)."""
        self.index = int(index)
        self.index_label.setText(f"U-{self.index:02d}")

    def set_detail(self, key: str, default: str, **params: Any) -> None:
        """Store a translatable meta line source (dest / parts)."""
        self.detail = (key, default, dict(params))

    def apply_controls(self) -> None:
        """Enable controls only from the last real state and job id we saw."""
        has_job = bool(self.job_id)
        # A single PUT cannot be paused mid-request; do not offer a button that
        # would only lie. Multipart parts are checked between requests.
        pausable = self.mode != "single"
        self.pause_button.setEnabled(
            has_job and self.state_code in _PAUSABLE_STATES and pausable
        )
        self.resume_button.setEnabled(has_job and self.state_code in _RESUMABLE_STATES)
        self.cancel_button.setEnabled(has_job and self.state_code in _CANCELABLE_STATES)

    def _on_details_toggled(self, checked: bool) -> None:
        self.details_label.setVisible(bool(checked))


class UploadView(PageBase):
    """The Upload page: plan sheet + job strips + Start/Cancel/Refresh."""

    page_id = "upload"
    page_index = 2
    title_key = "page.upload.title"
    title_default = "UPLOAD"
    subtitle_key = "page.upload.subtitle"
    subtitle_default = "Single PUT or multipart, planned part by part and resumable."

    def __init__(
        self,
        translator: Translator,
        controller: UploadController | None = None,
        parent: QWidget | None = None,
    ) -> None:
        # State that ``build_body``/``retranslate`` read during
        # ``PageBase.__init__`` must exist before it runs.
        self._controller: UploadController | None = None
        self._rows: dict[str, UploadJobRow] = {}
        self._plan: PublishPlan | None = None
        self._plan_segments: list[QFrame] = []
        self._last_issues: tuple[ValidationIssue, ...] = ()
        self._result_text: tuple[str, str, dict[str, Any]] | None = None
        self._busy = False
        self._status_code = "ready"
        super().__init__(translator, parent)
        layout = self._content.layout()
        if layout is not None:
            layout.setStretchFactor(self._body, 1)
        if controller is not None:
            self.bind_controller(controller)

    # -- page construction -------------------------------------------------
    def build_body(self, parent: QWidget) -> QWidget:  # noqa: D401
        """The real page body (overrides the page body card)."""
        body = QFrame(parent)
        self._body = body
        body.setObjectName("uploadBody")
        body.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        body.setMinimumSize(0, 0)

        outer = QVBoxLayout(body)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)

        # -- status stamp + batch activity + intent buttons ---------------
        head = QHBoxLayout()
        head.setSpacing(8)
        self.status_label = QLabel(body)
        self.status_label.setObjectName("uploadStatus")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        self.status_label.setProperty("state", self._status_code)
        self.progress = QProgressBar(body)
        self.progress.setObjectName("uploadProgress")
        self.progress.setRange(0, 0)  # indeterminate: no invented percentage
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.progress.setVisible(False)
        self.refresh_button = QPushButton(body)
        self.refresh_button.setObjectName("uploadRefreshButton")
        self.start_button = QPushButton(body)
        self.start_button.setObjectName("uploadStartButton")
        self.start_button.setEnabled(False)
        self.cancel_button = QPushButton(body)
        self.cancel_button.setObjectName("uploadCancelButton")
        self.cancel_button.setEnabled(False)
        for button in (self.refresh_button, self.start_button, self.cancel_button):
            # Compact mono controls on the sheet head; never stretch with the row.
            button.setSizePolicy(
                QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
            )
        head.addWidget(self.status_label, 0)
        head.addStretch(1)
        head.addWidget(self.refresh_button, 0)
        head.addWidget(self.start_button, 0)
        head.addWidget(self.cancel_button, 0)
        outer.addLayout(head)
        outer.addWidget(self.progress)

        # -- blocked / issue banner (shared widget, base QSS) --------------
        self.banner = Banner(self._translator, tone="warning", parent=body)
        self.message_label = self.banner.text_label
        self.banner.set_text("")
        outer.addWidget(self.banner)

        # -- stat tiles: to upload / cached / excluded / bytes -------------
        self.stats_row = QWidget(body)
        self.stats_row.setObjectName("uploadStats")
        self.stats_row.setMinimumSize(0, 0)
        self.stats_row.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        stats = QHBoxLayout(self.stats_row)
        stats.setContentsMargins(0, 0, 0, 0)
        stats.setSpacing(8)
        self.stat_upload = StatTile(self._translator, tone="signal", parent=self.stats_row)
        self.stat_cached = StatTile(self._translator, tone="plain", parent=self.stats_row)
        self.stat_excluded = StatTile(self._translator, tone="plain", parent=self.stats_row)
        self.stat_bytes = StatTile(self._translator, tone="lime", parent=self.stats_row)
        for tile in (self.stat_upload, self.stat_cached, self.stat_excluded, self.stat_bytes):
            stats.addWidget(tile, 1)
        self.stats_row.setVisible(False)
        outer.addWidget(self.stats_row)

        # -- segmented transfer plan + honest summary ----------------------
        self.plan_block = QFrame(body)
        self.plan_block.setObjectName("uploadPlanBlock")
        self.plan_block.setMinimumSize(0, 0)
        plan_layout = QVBoxLayout(self.plan_block)
        plan_layout.setContentsMargins(0, 0, 0, 0)
        plan_layout.setSpacing(6)
        self.plan_bar = QWidget(self.plan_block)
        self.plan_bar.setObjectName("uploadPlanBar")
        self.plan_bar.setFixedHeight(16)
        self.plan_bar.setMinimumWidth(0)
        self._plan_bar_layout = QHBoxLayout(self.plan_bar)
        self._plan_bar_layout.setContentsMargins(0, 0, 0, 0)
        self._plan_bar_layout.setSpacing(2)
        self.summary_label = QLabel(self.plan_block)
        self.summary_label.setObjectName("uploadSummary")
        self.summary_label.setWordWrap(True)
        self.summary_label.setMinimumWidth(0)
        self.summary_label.setVisible(False)
        plan_layout.addWidget(self.plan_bar)
        plan_layout.addWidget(self.summary_label)
        self.plan_block.setVisible(False)
        outer.addWidget(self.plan_block)

        # -- job strips -----------------------------------------------------
        self.rows_container = QWidget(body)
        self.rows_container.setObjectName("uploadRows")
        self.rows_container.setMinimumSize(0, 0)
        self.rows_container.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
        )
        self._rows_layout = QVBoxLayout(self.rows_container)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(6)
        self.rows_container.setVisible(False)
        outer.addWidget(self.rows_container)

        # -- empty state ----------------------------------------------------
        self.empty_card = QFrame(body)
        self.empty_card.setObjectName("uploadEmpty")
        self.empty_card.setMinimumSize(0, 112)
        self.empty_card.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        empty_layout = QVBoxLayout(self.empty_card)
        empty_layout.setContentsMargins(24, 22, 24, 22)
        empty_layout.setSpacing(6)
        self.empty_title = QLabel(self.empty_card)
        self.empty_title.setObjectName("uploadEmptyTitle")
        self.empty_body = QLabel(self.empty_card)
        self.empty_body.setObjectName("uploadEmptyBody")
        self.empty_body.setWordWrap(True)
        self.empty_body.setMinimumWidth(0)
        empty_layout.addStretch(1)
        empty_layout.addWidget(self.empty_title)
        empty_layout.addWidget(self.empty_body)
        empty_layout.addStretch(1)
        outer.addWidget(self.empty_card)

        # -- result strip ---------------------------------------------------
        self.result_label = QLabel(body)
        self.result_label.setObjectName("uploadResult")
        self.result_label.setWordWrap(True)
        self.result_label.setMinimumWidth(0)
        self.result_label.setProperty("state", "finished")
        self.result_label.setVisible(False)
        outer.addWidget(self.result_label)
        outer.addStretch(1)

        # Intent only: every handler forwards to the controller.
        self.refresh_button.clicked.connect(self.refresh)
        self.start_button.clicked.connect(self.start)
        self.cancel_button.clicked.connect(self.cancel)
        self._apply_status()
        self._update_actions()
        self._update_empty_state()
        return body

    # -- controller wiring -------------------------------------------------
    def bind_controller(self, controller: UploadController) -> None:
        """Attach (or replace) the controller this page renders."""
        self._controller = controller
        controller.planReady.connect(self.apply_plan)
        controller.planCleared.connect(self.clear_plan)
        controller.progress.connect(self.on_progress)
        controller.finished.connect(self.apply_result)
        controller.failed.connect(self.show_failure)
        controller.cancelRequested.connect(self.on_cancel_requested)
        controller.jobsChanged.connect(self.apply_jobs)
        controller.errorOccurred.connect(self.show_issues)
        controller.busyChanged.connect(self.set_busy)
        self._update_actions()

    @property
    def controller(self) -> UploadController | None:
        return self._controller

    @property
    def plan(self) -> PublishPlan | None:
        return self._plan

    def job_rows(self) -> dict[str, UploadJobRow]:
        """The live rows by key (tests and diagnostics)."""
        return dict(self._rows)

    def plan_segments(self) -> tuple[QFrame, ...]:
        """The plan-bar blocks currently rendered (presentation diagnostics)."""
        return tuple(self._plan_segments)

    # -- intent ------------------------------------------------------------
    def refresh(self) -> None:
        """Ask the controller to replan (the page's entry point)."""
        if self._controller is not None:
            self._controller.refresh()

    def start(self) -> None:
        """Ask the controller to run the planned batch."""
        if self._controller is not None:
            self._status_code = "uploading"
            self._apply_status()
            self._controller.start()

    def cancel(self) -> None:
        """Ask the controller to forward a cooperative cancel."""
        if self._controller is not None:
            self._controller.cancel()

    def pause(self, job_id: str) -> None:
        """Ask the controller to pause one job (cooperative)."""
        if self._controller is not None:
            self._controller.pause(job_id)

    def resume(self, job_id: str) -> None:
        """Ask the controller to resume one paused job."""
        if self._controller is not None:
            self._controller.resume(job_id)

    def cancel_job(self, job_id: str) -> None:
        """Ask the controller to cancel one job (breakpoint kept)."""
        if self._controller is not None:
            self._controller.cancel_job(job_id)

    def on_enter(self) -> None:
        """Called when the page becomes visible (router hook)."""
        self.refresh()

    # -- plan in -----------------------------------------------------------
    def apply_plan(self, plan: PublishPlan | None) -> None:
        """Render one plan: stats, plan bar, one row per upload item, issues."""
        self._plan = plan
        self._clear_rows()
        if plan is not None:
            for item in plan.items:
                if item.action is PlanAction.UPLOAD:
                    row = self._add_row(item.key, item.size)
                    row.set_detail(
                        "upload.job.tooltip",
                        "{dest} · {parts} part(s)",
                        dest=item.dest,
                        parts=int(item.parts),
                    )
                    self._apply_row_text(row)
        self._rebuild_plan_bar()
        self._render_summary()
        self.show_issues(plan.issues if plan is not None else ())
        self._status_code = (
            "blocked" if plan is not None and plan.blocking else "ready"
        )
        self._apply_status()
        self._update_actions()
        self._update_empty_state()

    def clear_plan(self) -> None:
        """Drop the rendered plan (a replan failed / no profile): empty state."""
        self._plan = None
        self._clear_rows()
        self._rebuild_plan_bar()
        self.summary_label.setText("")
        self.summary_label.setVisible(False)
        self._status_code = "ready"
        self._apply_status()
        self._update_actions()
        self._update_empty_state()

    def _add_row(self, key: str, size: int | None) -> UploadJobRow:
        row = UploadJobRow(key, self.rows_container, index=len(self._rows) + 1)
        row.total = None if size is None else int(size)
        row.pauseRequested.connect(self.pause)
        row.resumeRequested.connect(self.resume)
        row.cancelRequested.connect(self.cancel_job)
        row.details_button.toggled.connect(
            lambda _checked, target=row: self._apply_controls_text(target)
        )
        self._rows[key] = row
        self._rows_layout.addWidget(row)
        self._apply_row_text(row)
        return row

    def _clear_rows(self) -> None:
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._rows.clear()

    # -- plan bar / stats ---------------------------------------------------
    def _rebuild_plan_bar(self) -> None:
        """One block per planned item, grouped by action; never a percentage."""
        while self._plan_bar_layout.count():
            item = self._plan_bar_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._plan_segments = []
        plan = self._plan
        if plan is None:
            return
        kinds: list[str] = []
        for kind, action in _PLAN_BAR_KINDS:
            kinds.extend(kind for item in plan.items if item.action is action)
        visible = kinds[:_MAX_PLAN_SEGMENTS]
        for kind in visible:
            segment = QFrame(self.plan_bar)
            segment.setObjectName("uploadPlanSegment")
            segment.setProperty("kind", kind)
            segment.setFixedHeight(16)
            segment.setMinimumWidth(6)
            segment.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            self._plan_bar_layout.addWidget(segment, 1)
            self._plan_segments.append(segment)
        overflow = len(kinds) - len(visible)
        if overflow > 0:
            more = QLabel(f"+{overflow}", self.plan_bar)
            more.setObjectName("uploadPlanMore")
            more.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self._plan_bar_layout.addWidget(more, 0)

    def _render_stats(self) -> None:
        """Fill the four stat tiles from the plan's own totals (no estimates)."""
        plan = self._plan
        if plan is None:
            return
        totals = plan.totals or {}
        upload = int(totals.get("upload_count", 0) or 0)
        skip = int(totals.get("skip_count", 0) or 0)
        excluded = int(totals.get("excluded_count", 0) or 0)
        total_bytes = int(totals.get("total_bytes", 0) or 0)
        unknown = int(totals.get("unknown_size_count", 0) or 0)
        class_a = int(totals.get("class_a_estimate", 0) or 0)

        self.stat_upload.set_data(
            self._translator.tr("upload.stat.to_upload", "TO UPLOAD"),
            str(upload),
            self._translator.tr(
                "upload.stat.class_a", "{count} Class A req", count=class_a
            ),
        )
        self.stat_cached.set_data(
            self._translator.tr("upload.stat.cached", "CACHED"),
            str(skip),
            self._translator.tr("upload.stat.cached_meta", "already in bucket")
            if skip
            else "",
        )
        self.stat_excluded.set_data(
            self._translator.tr("upload.stat.excluded", "EXCLUDED"),
            str(excluded),
            self._translator.tr("upload.stat.excluded_meta", "sync disabled")
            if excluded
            else "",
        )
        self.stat_bytes.set_data(
            self._translator.tr("upload.stat.bytes", "TOTAL BYTES"),
            format_bytes(total_bytes),
            self._translator.tr(
                "upload.plan.unknown", "{count} unknown size", count=unknown
            )
            if unknown
            else "",
        )
        for tile, key, default in (
            (self.stat_upload, "upload.stat.to_upload", "TO UPLOAD"),
            (self.stat_cached, "upload.stat.cached", "CACHED"),
            (self.stat_excluded, "upload.stat.excluded", "EXCLUDED"),
            (self.stat_bytes, "upload.stat.bytes", "TOTAL BYTES"),
        ):
            tile.setAccessibleName(self._translator.tr(key, default))

    # -- live progress -----------------------------------------------------
    def on_progress(self, job_progress: object) -> None:
        """Apply one *real* ``JobProgress`` frame to its row."""
        key = str(getattr(job_progress, "key", "") or "")
        row = self._rows.get(key)
        if row is None:
            return
        if row.state_code in {"planned", "queued", "uploading"}:
            # A JobProgress frame carries bytes, not a state: never downgrade a
            # paused/verifying row back to "uploading" on a stale frame.
            row.state_code = "uploading"
        row.job_id = str(getattr(job_progress, "job_id", "") or "") or row.job_id
        row.uploaded = int(getattr(job_progress, "uploaded_bytes", 0) or 0)
        total = int(getattr(job_progress, "total_bytes", 0) or 0)
        if total:
            row.total = total
        self._apply_row_text(row)

    def apply_jobs(self, views: object) -> None:
        """Render the controller's real ``UploadJobView`` snapshots.

        Only fields the DTO carries are written; a row created from the plan
        gets its job id here, so controls unlock exactly when a job exists.
        """
        for view in tuple(views or ()):  # type: ignore[arg-type]
            key = str(getattr(view, "key", "") or "")
            if not key:
                continue
            row = self._rows.get(key)
            if row is None:
                row = self._add_row(key, getattr(view, "size", None))
            row.job_id = str(getattr(view, "job_id", "") or "")
            state = getattr(view, "state", None)
            row.state_code = _JOB_STATE_CODES.get(state, row.state_code)
            row.uploaded = int(getattr(view, "uploaded_bytes", 0) or 0)
            size = getattr(view, "size", None)
            if size is not None:
                row.total = int(size)
            row.error_code = getattr(view, "error_code", None)
            row.checksum_level = str(getattr(view, "checksum_level", "") or "")
            row.mode = str(getattr(view, "mode", "") or "")
            self._apply_row_text(row)
        self._update_empty_state()

    # -- results -----------------------------------------------------------
    def apply_result(self, result: object) -> None:
        """Render the terminal state of every job of the batch."""
        done = failed = canceled = 0
        for job in tuple(getattr(result, "jobs", ()) or ()):
            key = str(getattr(job, "key", "") or "")
            state_code = _JOB_STATE_CODES.get(getattr(job, "state", None), "failed")
            row = self._rows.get(key)
            if row is None:
                row = self._add_row(key, getattr(job, "size", None))
            row.state_code = state_code
            row.job_id = str(getattr(job, "id", "") or "") or row.job_id
            row.uploaded = int(getattr(job, "uploaded_bytes", 0) or 0)
            row.checksum_level = str(getattr(job, "checksum_level", "") or "")
            plan = getattr(job, "plan", None)
            row.mode = str(getattr(plan, "mode", "") or "")
            row.error_code = None
            size = getattr(job, "size", None)
            if size is not None:
                row.total = int(size)
            error = getattr(job, "error", None)
            if error is not None:
                # Error codes/details are data the UI may show verbatim.
                row.detail = None
                code = str(getattr(error, "code", "") or "")
                detail = str(getattr(error, "detail", "") or "")
                row.error_code = code or None
                row.setToolTip(" ".join(part for part in (code, detail) if part))
            self._apply_row_text(row)
            if state_code == "completed":
                done += 1
            elif state_code == "failed":
                failed += 1
            elif state_code == "canceled":
                canceled += 1
        if bool(getattr(result, "canceled", False)) and not canceled:
            canceled = 1
        self.result_label.setProperty("state", "failed" if failed else "finished")
        self._set_result_text(
            "upload.result.summary",
            "{done} completed · {failed} failed · {canceled} canceled",
            done=done,
            failed=failed,
            canceled=canceled,
        )
        self._status_code = "failed" if failed else "finished"
        self._apply_status()
        self._update_empty_state()

    def show_failure(self, code: str) -> None:
        """Render the stable error code of a failed batch."""
        self.result_label.setProperty("state", "failed")
        self._set_result_text(
            "upload.result.failed", "Upload failed ({code}).", code=str(code)
        )
        self._status_code = "failed"
        self._apply_status()

    def on_cancel_requested(self, accepted: bool) -> None:
        """Show that a cancel request is being honoured (or not)."""
        if accepted:
            self._status_code = "canceling"
            self._apply_status()

    # -- issues ------------------------------------------------------------
    def show_issues(self, issues: object) -> None:
        """Render ``tuple[ValidationIssue, ...]`` in the issue banner."""
        self._last_issues = tuple(issues or ())  # type: ignore[arg-type]
        if not self._last_issues:
            self.banner.set_text("")
            return
        self.banner.set_tone("warning")
        self.banner.set_text(
            " · ".join(self._issue_text(issue) for issue in self._last_issues)
        )

    def _issue_text(self, issue: ValidationIssue) -> str:
        extra = _EXTRA_ISSUE_DEFAULTS.get(issue.code)
        if extra is not None:
            return self._translator.tr(extra[0], extra[1])
        return issue_text(self._translator, issue)

    # -- busy / status -----------------------------------------------------
    def set_busy(self, busy: bool) -> None:
        self._busy = bool(busy)
        self.progress.setVisible(self._busy)
        if not self._busy and self._status_code == "uploading":
            # Planning also flips the busy flag; only ``start()`` should claim
            # "uploading", and a completed batch replaces it with its result.
            self._status_code = "ready"
        self._apply_status()
        self._update_actions()
        self._update_empty_state()

    def _apply_status(self) -> None:
        key, default = _STATE_LABELS.get(self._status_code, _STATE_LABELS["ready"])
        self.status_label.setText(self._translator.tr(key, default))
        self.status_label.setProperty("state", self._status_code)
        _repolish(self.status_label)
        self.status_label.setAccessibleName(self.status_label.text())

    def _update_actions(self) -> None:
        plan = self._plan
        has_work = plan is not None and any(
            item.action is PlanAction.UPLOAD for item in plan.items
        )
        self.start_button.setEnabled(
            has_work and plan is not None and not plan.blocking and not self._busy
        )
        self.refresh_button.setEnabled(not self._busy)
        self.cancel_button.setEnabled(self._busy)

    def _update_empty_state(self) -> None:
        has_rows = bool(self._rows)
        has_plan = self._plan is not None
        self.rows_container.setVisible(has_rows)
        self.stats_row.setVisible(has_plan)
        self.plan_block.setVisible(has_plan)
        self.empty_card.setVisible(not has_rows and not self._busy)

    # -- text rendering ----------------------------------------------------
    def _render_summary(self) -> None:
        plan = self._plan
        self._render_stats()
        if plan is None:
            self.summary_label.setText("")
            self.summary_label.setVisible(False)
            return
        totals = plan.totals or {}
        text = self._translator.tr(
            "upload.plan.summary",
            "{upload} to upload · {skip} cached · {excluded} excluded · {bytes} total",
            upload=int(totals.get("upload_count", 0) or 0),
            skip=int(totals.get("skip_count", 0) or 0),
            excluded=int(totals.get("excluded_count", 0) or 0),
            bytes=format_bytes(int(totals.get("total_bytes", 0) or 0)),
        )
        unknown = int(totals.get("unknown_size_count", 0) or 0)
        if unknown:
            text += " · " + self._translator.tr(
                "upload.plan.unknown", "{count} unknown size", count=unknown
            )
        self.summary_label.setText(text)
        self.summary_label.setAccessibleName(
            self._translator.tr("upload.plan.aria", "Publish plan summary")
        )
        self.summary_label.setVisible(True)

    def _apply_row_text(self, row: UploadJobRow) -> None:
        key, default = _JOB_STATE_LABELS.get(
            row.state_code, _JOB_STATE_LABELS["queued"]
        )
        row.index_label.setText(f"U-{row.index:02d}")
        row.key_label.setText(row.key)
        row.state_label.setText(self._translator.tr(key, default))
        row.state_label.setProperty("state", row.state_code)
        _repolish(row.state_label)
        row.setProperty("state", row.state_code)
        _repolish(row)
        row.bytes_label.setText(self._bytes_text(row))
        meta = self._meta_text(row)
        row.meta_label.setText(meta)
        row.meta_label.setVisible(bool(meta))
        if row.detail is not None:
            detail_key, detail_default, params = row.detail
            row.setToolTip(self._translator.tr(detail_key, detail_default, **params))
        self._apply_controls_text(row)
        self._apply_track(row)

    def _apply_controls_text(self, row: UploadJobRow) -> None:
        """Translate the control labels and derive enablement from the state."""
        translator = self._translator
        row.pause_button.setText(translator.tr("upload.job.action.pause", "PAUSE"))
        row.resume_button.setText(translator.tr("upload.job.action.resume", "RESUME"))
        # The row cancel is the same verb as the batch cancel: reuse its key.
        row.cancel_button.setText(translator.tr("upload.action.cancel", "CANCEL"))
        showing = row.details_button.isChecked()
        row.details_button.setText(
            translator.tr("upload.job.action.hide_details", "HIDE")
            if showing
            else translator.tr("upload.job.action.details", "DETAILS")
        )
        row.details_label.setText(self._details_text(row))
        row.details_label.setVisible(bool(showing))
        row.apply_controls()

    def _details_text(self, row: UploadJobRow) -> str:
        """One factual details line: checksum level, real bytes, error code."""
        level = row.checksum_level or EM_DASH
        uploaded = EM_DASH if row.uploaded is None else format_bytes(row.uploaded)
        size = EM_DASH if row.total is None else format_bytes(row.total)
        text = self._translator.tr(
            "upload.job.details.meta",
            "checksum {level} · {uploaded} / {size}",
            level=level,
            uploaded=uploaded,
            size=size,
        )
        if row.error_code:
            text += " · " + self._translator.tr(
                "upload.job.details.error",
                "error {code}",
                code=row.error_code,
            )
        return text

    def _meta_text(self, row: UploadJobRow) -> str:
        if row.detail is None:
            return ""
        key, default, params = row.detail
        return self._translator.tr(key, default, **params)

    def _apply_track(self, row: UploadJobRow) -> None:
        """Indeterminate only while the job is really running; terminal=fact."""
        row.track.setProperty("state", row.state_code)
        if row.state_code in _BUSY_ROW_STATES:
            row.track.setRange(0, 0)
        else:
            row.track.setRange(0, 1)
            row.track.setValue(1 if row.state_code == "completed" else 0)
        _repolish(row.track)

    @staticmethod
    def _bytes_text(row: UploadJobRow) -> str:
        if row.total is None:
            return EM_DASH
        if row.uploaded is None:
            return format_bytes(row.total)
        return f"{format_bytes(row.uploaded)} / {format_bytes(row.total)}"

    def _set_result_text(self, key: str, default: str, **params: Any) -> None:
        self._result_text = (key, default, dict(params))
        self._apply_result_text()

    def _apply_result_text(self) -> None:
        if self._result_text is None:
            self.result_label.setText("")
            self.result_label.setVisible(False)
            return
        key, default, params = self._result_text
        self.result_label.setText(self._translator.tr(key, default, **params))
        _repolish(self.result_label)
        self.result_label.setVisible(True)

    # -- i18n --------------------------------------------------------------
    def retranslate(self, translator: Translator) -> None:
        """Swap every page string; never recreate a widget."""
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

        if not hasattr(self, "start_button"):
            return
        self.refresh_button.setText(
            translator.tr("upload.action.refresh", "REFRESH PLAN")
        )
        self.start_button.setText(translator.tr("upload.action.start", "START UPLOAD"))
        self.cancel_button.setText(translator.tr("upload.action.cancel", "CANCEL"))
        self.progress.setAccessibleName(
            translator.tr("upload.progress.aria", "Upload progress")
        )
        self.rows_container.setAccessibleName(
            translator.tr("upload.jobs.aria", "Upload jobs")
        )
        self.plan_bar.setAccessibleName(
            translator.tr("upload.plan.aria", "Publish plan summary")
        )
        self.empty_title.setText(
            translator.tr("upload.empty.title", "NOTHING TO PUBLISH")
        )
        self.empty_body.setText(
            translator.tr(
                "upload.empty.body",
                "Add entries and configure a bucket profile; the plan appears here.",
            )
        )
        for row in self._rows.values():
            self._apply_row_text(row)
        self._render_summary()
        self._apply_status()
        self.show_issues(self._last_issues)
        self._apply_result_text()


__all__ = ["UploadJobRow", "UploadView"]
