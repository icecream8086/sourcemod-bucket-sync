"""``UploadView``: rendering, button wiring and the empty/busy/blocked states.

The page is driven through its own widgets (``click()``) and through the
controller signals, with the signal-compatible ``FakeUploadController`` from
``tests/upload_ui_fakes.py`` -- no service, no thread, no real upload.
"""

from __future__ import annotations

import pytest

from bucket_publisher.application.jobs import UploadState
from bucket_publisher.domain.validation import make_issue
from bucket_publisher.ui.views.upload import UploadJobRow, UploadView
from ui_fakes import translator
from upload_ui_fakes import (
    FakeUploadController,
    make_job,
    make_job_view,
    make_plan,
    make_result,
    publish_progress,
)


@pytest.fixture
def fake_controller() -> FakeUploadController:
    return FakeUploadController()


@pytest.fixture
def view(qtbot, fake_controller) -> UploadView:
    widget = UploadView(translator(), fake_controller)
    qtbot.addWidget(widget)
    widget.show()
    return widget


# --------------------------------------------------------------------------- #
# construction / empty state
# --------------------------------------------------------------------------- #
def test_fresh_page_shows_the_empty_state(view) -> None:
    assert view.job_rows() == {}
    assert view.empty_card.isVisibleTo(view)
    assert not view.rows_container.isVisibleTo(view)
    assert not view.progress.isVisibleTo(view)
    assert not view.summary_label.isVisibleTo(view)
    assert not view.start_button.isEnabled()
    assert not view.cancel_button.isEnabled()
    assert view.refresh_button.isEnabled()


def test_constructible_without_a_controller(qtbot) -> None:
    widget = UploadView(translator())
    qtbot.addWidget(widget)
    widget.show()
    assert widget.controller is None
    assert widget.plan is None
    # Inert but present, like the other placeholder pages.
    assert widget.refresh_button.isEnabled()
    assert not widget.start_button.isEnabled()


# --------------------------------------------------------------------------- #
# plan rendering
# --------------------------------------------------------------------------- #
def test_apply_plan_renders_one_row_per_upload_item(view) -> None:
    view.apply_plan(
        make_plan(
            upload=("maps/a.bsp", "maps/b.bsp"),
            skip=("maps/c.bsp",),
            excluded=("maps/d.bsp",),
            size=2048,
        )
    )

    assert set(view.job_rows()) == {"maps/a.bsp", "maps/b.bsp"}
    assert view.start_button.isEnabled()
    assert not view.empty_card.isVisibleTo(view)
    assert view.rows_container.isVisibleTo(view)
    summary = view.summary_label.text()
    assert summary and "2" in summary  # two items to upload
    assert "4.0 KiB" in summary  # 2 x 2048 B total
    row = view.job_rows()["maps/a.bsp"]
    assert isinstance(row, UploadJobRow)
    assert row.state_label.text() == view._translator.tr(
        "upload.job.state.queued", "QUEUED"
    )
    assert row.bytes_label.text() == "2.0 KiB"


def test_a_blocked_plan_disables_start_and_shows_the_issues(view) -> None:
    issue = make_issue("UPLOAD_EMPTY_FILE", params={"key": "maps/a.bsp"})
    view.apply_plan(make_plan(upload=("maps/a.bsp",), issues=(issue,)))

    assert view.plan is not None and view.plan.blocking
    assert not view.start_button.isEnabled()
    assert view.message_label.isVisibleTo(view)
    assert view.message_label.text()


def test_apply_plan_replaces_stale_rows(view) -> None:
    view.apply_plan(make_plan(upload=("maps/a.bsp", "maps/b.bsp")))
    first = view.job_rows()["maps/a.bsp"]

    view.apply_plan(make_plan(upload=("maps/c.bsp",)))

    assert set(view.job_rows()) == {"maps/c.bsp"}
    assert view.job_rows()["maps/c.bsp"] is not first


def test_clear_plan_drops_the_rows_and_restores_the_empty_state(view) -> None:
    view.apply_plan(make_plan(upload=("maps/a.bsp",)))

    view.clear_plan()

    assert view.job_rows() == {}
    assert view.plan is None
    assert view.empty_card.isVisibleTo(view)
    assert not view.rows_container.isVisibleTo(view)
    assert not view.start_button.isEnabled()
    assert not view.summary_label.isVisible()


# --------------------------------------------------------------------------- #
# busy / progress
# --------------------------------------------------------------------------- #
def test_busy_state_toggles_actions_and_an_indeterminate_bar(view) -> None:
    view.apply_plan(make_plan(upload=("maps/a.bsp",)))
    view.set_busy(True)

    assert view.progress.isVisibleTo(view)
    # Honest progress: indeterminate, never a fabricated percentage.
    assert (view.progress.minimum(), view.progress.maximum()) == (0, 0)
    assert view.progress.isTextVisible() is False
    assert not view.start_button.isEnabled()
    assert not view.refresh_button.isEnabled()
    assert view.cancel_button.isEnabled()

    view.set_busy(False)

    assert not view.progress.isVisibleTo(view)
    assert view.start_button.isEnabled()
    assert view.refresh_button.isEnabled()
    assert not view.cancel_button.isEnabled()


def test_progress_frames_update_the_row_with_real_bytes(view) -> None:
    view.apply_plan(make_plan(upload=("maps/a.bsp",), size=4096))

    view.on_progress(publish_progress("maps/a.bsp", uploaded=2048, total=4096))

    row = view.job_rows()["maps/a.bsp"]
    assert row.state_label.text() == view._translator.tr(
        "upload.job.state.uploading", "UPLOADING"
    )
    assert row.bytes_label.text() == "2.0 KiB / 4.0 KiB"


def test_progress_for_an_unknown_key_is_ignored(view) -> None:
    view.apply_plan(make_plan(upload=("maps/a.bsp",)))
    view.on_progress(publish_progress("maps/elsewhere.bsp"))
    assert view.job_rows()["maps/a.bsp"].state_code == "queued"


# --------------------------------------------------------------------------- #
# results / issues / cancel
# --------------------------------------------------------------------------- #
def test_apply_result_marks_rows_and_shows_the_summary(view) -> None:
    plan = make_plan(upload=("maps/a.bsp", "maps/b.bsp"))
    view.apply_plan(plan)
    result = make_result(
        plan=plan,
        jobs=(
            make_job("maps/a.bsp", state=UploadState.COMPLETED),
            make_job("maps/b.bsp", state=UploadState.FAILED, uploaded_bytes=0),
        ),
    )

    view.apply_result(result)

    rows = view.job_rows()
    assert rows["maps/a.bsp"].state_label.text() == view._translator.tr(
        "upload.job.state.completed", "DONE"
    )
    assert rows["maps/b.bsp"].state_label.text() == view._translator.tr(
        "upload.job.state.failed", "FAILED"
    )
    assert view.result_label.isVisibleTo(view)
    assert "1" in view.result_label.text()
    assert view._translator.tr("upload.state.failed", "FAILED") in view.status_label.text()
    # A terminal job can never be paused/cancelled again.
    assert not rows["maps/a.bsp"].pause_button.isEnabled()
    assert not rows["maps/b.bsp"].pause_button.isEnabled()
    assert not rows["maps/b.bsp"].cancel_button.isEnabled()


def test_show_failure_renders_the_stable_code(view) -> None:
    view.show_failure("UPLOAD_EMPTY_FILE")
    assert view.result_label.isVisibleTo(view)
    assert "UPLOAD_EMPTY_FILE" in view.result_label.text()


def test_cancel_unsupported_issue_gets_its_own_sentence(view) -> None:
    view.show_issues((make_issue("UPLOAD_CANCEL_UNSUPPORTED"),))
    assert view.message_label.isVisibleTo(view)
    assert view.message_label.text() == view._translator.tr(
        "upload.err.cancel_unsupported",
        "This build cannot cancel a running upload yet.",
    )


def test_cancel_request_is_shown_while_the_runner_acknowledges(view) -> None:
    view.apply_plan(make_plan(upload=("maps/a.bsp",)))
    view.set_busy(True)
    view.on_cancel_requested(True)
    assert view.status_label.text() == view._translator.tr(
        "upload.state.canceling", "CANCELING…"
    )


def test_show_issues_and_clear(view) -> None:
    view.show_issues((make_issue("KEY_EMPTY"),))
    assert view.message_label.isVisibleTo(view)
    assert view.message_label.text()

    view.show_issues(())
    assert not view.message_label.isVisible()


# --------------------------------------------------------------------------- #
# controller wiring
# --------------------------------------------------------------------------- #
def test_bind_controller_receives_signals(qtbot, fake_controller) -> None:
    widget = UploadView(translator())
    qtbot.addWidget(widget)
    widget.show()
    widget.bind_controller(fake_controller)

    fake_controller.planReady.emit(make_plan(upload=("maps/a.bsp",)))
    assert set(widget.job_rows()) == {"maps/a.bsp"}

    fake_controller.busyChanged.emit(True)
    assert widget.progress.isVisibleTo(widget)

    fake_controller.finished.emit(make_result(jobs=(make_job("maps/a.bsp"),)))
    assert widget.result_label.isVisibleTo(widget)


def test_buttons_forward_intent(view, fake_controller) -> None:
    view.refresh_button.click()
    assert fake_controller.calls_named("refresh")

    view.apply_plan(make_plan(upload=("maps/a.bsp",)))
    view.start_button.click()
    assert fake_controller.calls_named("start")

    view.set_busy(True)
    view.cancel_button.click()
    assert fake_controller.calls_named("cancel")


def test_on_enter_refreshes(view, fake_controller) -> None:
    view.on_enter()
    assert fake_controller.calls_named("refresh")


# --------------------------------------------------------------------------- #
# i18n
# --------------------------------------------------------------------------- #
# --------------------------------------------------------------------------- #
# field-sheet presentation (design pass)
# --------------------------------------------------------------------------- #
def test_plan_renders_stat_tiles_and_a_segmented_plan_bar(view) -> None:
    view.apply_plan(
        make_plan(
            upload=("maps/a.bsp", "maps/b.bsp"),
            skip=("maps/c.bsp",),
            excluded=("maps/d.bsp",),
            size=1024,
        )
    )

    assert view.stats_row.isVisibleTo(view)
    assert view.stat_upload.value.text() == "2"
    assert view.stat_cached.value.text() == "1"
    assert view.stat_excluded.value.text() == "1"
    assert view.stat_bytes.value.text() == "2.0 KiB"
    assert view.stat_upload.kicker.text() == view._translator.tr(
        "upload.stat.to_upload", "TO UPLOAD"
    )
    # Composition, not a fake percentage: one block per planned item, grouped.
    segments = view.plan_segments()
    assert [segment.property("kind") for segment in segments] == [
        "upload",
        "upload",
        "cached",
        "excluded",
    ]
    assert view.plan_bar.isVisibleTo(view)
    assert "2.0 KiB" in view.summary_label.text()


def test_job_strip_shows_mono_meta_pill_and_an_honest_track(view) -> None:
    view.apply_plan(make_plan(upload=("maps/a.bsp",), size=4096))
    row = view.job_rows()["maps/a.bsp"]

    assert row.objectName() == "uploadJobRow"
    assert row.index_label.text() == "U-01"
    assert row.meta_label.isVisibleTo(view)
    assert "maps/a.bsp" in row.meta_label.text()
    assert row.bytes_label.text() == "4.0 KiB"
    assert row.state_label.property("state") == "queued"
    assert (row.track.minimum(), row.track.maximum()) == (0, 1)
    assert row.track.value() == 0

    view.on_progress(publish_progress("maps/a.bsp", uploaded=1024, total=4096))

    # A running job's track is indeterminate: no invented ratio.
    assert (row.track.minimum(), row.track.maximum()) == (0, 0)
    assert row.state_label.property("state") == "uploading"
    assert row.bytes_label.text() == "1.0 KiB / 4.0 KiB"


def test_result_strip_and_status_stamp_carry_the_terminal_state(view) -> None:
    plan = make_plan(upload=("maps/a.bsp",))
    view.apply_plan(plan)
    view.apply_result(
        make_result(
            plan=plan,
            jobs=(make_job("maps/a.bsp", state=UploadState.FAILED, uploaded_bytes=0),),
        )
    )

    assert view.result_label.objectName() == "uploadResult"
    assert view.result_label.isVisibleTo(view)
    assert view.result_label.property("state") == "failed"
    assert view.status_label.property("state") == "failed"
    assert view.job_rows()["maps/a.bsp"].property("state") == "failed"


def test_retranslate_keeps_widgets_and_re_renders_rows(qtbot, fake_controller) -> None:
    widget = UploadView(translator("zh-CN"), fake_controller)
    qtbot.addWidget(widget)
    widget.show()
    widget.apply_plan(make_plan(upload=("maps/a.bsp",)))
    rows_before = widget.job_rows()
    buttons = (widget.refresh_button, widget.start_button, widget.cancel_button)
    row_buttons = (
        rows_before["maps/a.bsp"].pause_button,
        rows_before["maps/a.bsp"].resume_button,
        rows_before["maps/a.bsp"].cancel_button,
        rows_before["maps/a.bsp"].details_button,
    )
    title_before = widget.title.text()

    widget.retranslate(translator("en-US"))

    assert widget.job_rows().keys() == rows_before.keys()
    assert widget.job_rows()["maps/a.bsp"] is rows_before["maps/a.bsp"]
    assert (widget.refresh_button, widget.start_button, widget.cancel_button) == buttons
    row = widget.job_rows()["maps/a.bsp"]
    assert (
        row.pause_button,
        row.resume_button,
        row.cancel_button,
        row.details_button,
    ) == row_buttons
    assert row.pause_button.text() and row.resume_button.text()
    assert row.details_label.text()
    assert widget.title.text() != title_before  # packaged packs supply both
    assert widget.title.text() == translator("en-US").tr(
        "page.upload.title", "UPLOAD"
    )
    assert widget.summary_label.text()
    assert widget.job_rows()["maps/a.bsp"].state_label.text()
    assert widget.empty_title.text() and widget.empty_body.text()


# --------------------------------------------------------------------------- #
# per-job controls (pause / resume / cancel / details)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("state", "pause", "resume", "cancel"),
    [
        (UploadState.RUNNING, True, False, True),
        (UploadState.PAUSED, False, True, True),
        (UploadState.QUEUED, False, False, True),
        (UploadState.VERIFYING, False, False, False),
        (UploadState.CANCELING, False, False, False),
        (UploadState.COMPLETED, False, False, False),
        (UploadState.FAILED, False, False, False),
        (UploadState.CANCELED, False, False, False),
    ],
)
def test_row_controls_reflect_the_real_job_state(
    view, state, pause, resume, cancel
) -> None:
    view.apply_jobs((make_job_view(state=state),))

    row = view.job_rows()["maps/a.bsp"]
    assert row.pause_button.isEnabled() is pause
    assert row.resume_button.isEnabled() is resume
    assert row.cancel_button.isEnabled() is cancel


def test_plan_only_rows_have_no_job_controls(view) -> None:
    view.apply_plan(make_plan(upload=("maps/a.bsp",)))

    row = view.job_rows()["maps/a.bsp"]
    assert row.job_id == ""
    assert not row.pause_button.isEnabled()
    assert not row.resume_button.isEnabled()
    assert not row.cancel_button.isEnabled()


def test_row_controls_emit_intents_with_the_real_job_id(
    view, fake_controller
) -> None:
    view.apply_jobs((make_job_view(job_id="job-7", state=UploadState.PAUSED),))
    row = view.job_rows()["maps/a.bsp"]

    row.resume_button.click()
    assert fake_controller.calls_named("resume")[0][1] == ("job-7",)

    view.apply_jobs((make_job_view(job_id="job-7", state=UploadState.RUNNING),))
    row.pause_button.click()
    row.cancel_button.click()
    assert fake_controller.calls_named("pause")[0][1] == ("job-7",)
    assert fake_controller.calls_named("cancel_job")[0][1] == ("job-7",)


def test_details_toggle_shows_checksum_bytes_and_error(view) -> None:
    view.apply_jobs(
        (
            make_job_view(
                state=UploadState.FAILED,
                uploaded_bytes=1024,
                size=4096,
                error_code="UPLOAD_NETWORK",
                checksum_level="composite",
            ),
        )
    )
    row = view.job_rows()["maps/a.bsp"]

    assert not row.details_label.isVisibleTo(view)
    row.details_button.click()

    assert row.details_label.isVisibleTo(view)
    text = row.details_label.text()
    assert "composite" in text
    assert "1.0 KiB" in text and "4.0 KiB" in text
    assert "UPLOAD_NETWORK" in text
    assert row.details_button.text() == view._translator.tr(
        "upload.job.action.hide_details", "HIDE"
    )

    row.details_button.click()
    assert not row.details_label.isVisibleTo(view)


def test_apply_jobs_updates_plan_rows_and_adds_unplanned_ones(view) -> None:
    view.apply_plan(make_plan(upload=("maps/a.bsp",), size=4096))
    row = view.job_rows()["maps/a.bsp"]

    view.apply_jobs(
        (
            make_job_view(
                key="maps/a.bsp",
                state=UploadState.RUNNING,
                uploaded_bytes=2048,
                size=4096,
                checksum_level="full_object",
            ),
        )
    )
    assert row.state_label.text() == view._translator.tr(
        "upload.job.state.uploading", "UPLOADING"
    )
    assert row.bytes_label.text() == "2.0 KiB / 4.0 KiB"
    assert "full_object" in row.details_label.text()

    view.apply_jobs(
        (
            make_job_view(
                key="maps/z.bsp",
                state=UploadState.COMPLETED,
                uploaded_bytes=4096,
                size=4096,
                checksum_level="full_object",
            ),
        )
    )
    added = view.job_rows()["maps/z.bsp"]
    assert added.state_code == "completed"
    assert view.rows_container.isVisibleTo(view)
