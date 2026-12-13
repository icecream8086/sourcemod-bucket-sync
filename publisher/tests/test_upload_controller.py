"""``UploadController``: fake session factory + real ``TaskRunner`` + real signals.

The controller is driven exactly like the view drives it (method call) and every
assertion waits on a Qt signal or ``qtbot.waitUntil`` -- no ``sleep``, no polling
loop.  The session is a structural fake from ``tests/upload_ui_fakes.py``, so a
passing test proves the controller's own orchestration: profile resolution,
worker offload, ``plan``/``publish`` wiring, cancellation and honest signals.
"""

from __future__ import annotations

import ast
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QCoreApplication, QThread

from bucket_publisher.application.catalog_service import CatalogService
from bucket_publisher.application.jobs import UploadState
from bucket_publisher.application.publish_session import (
    PublishSession,
    UploadSessionFactory,
)
from bucket_publisher.domain.errors import ValidationFailure
from bucket_publisher.domain.validation import make_issue
from bucket_publisher.ui.controllers.upload_controller import (
    JOB_REFRESH_INTERVAL_MS,
    UPLOAD_CANCEL_UNSUPPORTED,
    UPLOAD_CONTROL_UNSUPPORTED,
    UPLOAD_JOB_UNKNOWN,
    UploadController,
)
from bucket_publisher.ui.tasks import TaskRunner
from fakes import FakeClock, FakeConfigStore, FakeEventBus, InMemoryCatalog
from upload_ui_fakes import (
    FakeEventSource,
    FakePublishSession,
    FakeUploadSessionFactory,
    make_job,
    make_job_view,
    make_plan,
    make_result,
    publish_progress,
)

SRC = Path(__file__).resolve().parents[1] / "src"
UI_ROOT = SRC / "bucket_publisher" / "ui"


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #
@pytest.fixture
def stack() -> SimpleNamespace:
    catalog = InMemoryCatalog()
    profiles = CatalogService(
        catalog, FakeConfigStore(), FakeEventBus(), FakeClock()
    )
    return SimpleNamespace(catalog=catalog, profiles=profiles)


@pytest.fixture
def runner(qtbot) -> TaskRunner:
    task_runner = TaskRunner()
    yield task_runner
    assert task_runner.wait_for_done(5000)
    qtbot.waitUntil(lambda: task_runner.pending == 0, timeout=3000)


def activate(stack: SimpleNamespace) -> int:
    profile = stack.catalog.add_profile()
    stack.profiles.set_active_profile(profile.id)
    return int(profile.id)


# --------------------------------------------------------------------------- #
# protocols
# --------------------------------------------------------------------------- #
def test_the_fakes_satisfy_the_session_protocols() -> None:
    session = FakePublishSession()
    assert isinstance(session, PublishSession)
    assert isinstance(FakeUploadSessionFactory(), UploadSessionFactory)


# --------------------------------------------------------------------------- #
# planning
# --------------------------------------------------------------------------- #
def test_refresh_without_a_profile_reports_profile_required(
    qtbot, stack, runner
) -> None:
    factory = FakeUploadSessionFactory()
    controller = UploadController(factory, stack.profiles, runner=runner)

    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker:
        controller.refresh()

    issues = blocker.args[0]
    assert [issue.code for issue in issues] == ["PROFILE_REQUIRED"]
    assert factory.sessions == []  # no bucket is built without a profile
    controller.deleteLater()


def test_refresh_publishes_the_plan_and_closes_the_session(
    qtbot, stack, runner
) -> None:
    profile_id = activate(stack)
    plan = make_plan()
    factory = FakeUploadSessionFactory(plan=plan)
    controller = UploadController(factory, stack.profiles, runner=runner)

    with qtbot.waitSignal(controller.planReady, timeout=3000) as blocker:
        controller.refresh()

    assert blocker.args[0] is plan
    assert controller.plan is plan
    assert factory.profile_ids == [profile_id]
    assert factory.last.call_names() == ["plan", "close"]
    controller.deleteLater()


def test_plan_errors_arrive_as_issues_and_the_session_is_still_closed(
    qtbot, stack, runner
) -> None:
    activate(stack)
    factory = FakeUploadSessionFactory(
        plan_error=ValidationFailure((make_issue("STORE_IO"),))
    )
    controller = UploadController(factory, stack.profiles, runner=runner)

    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker, \
            qtbot.waitSignal(controller.planCleared, timeout=3000):
        controller.refresh()

    assert [issue.code for issue in blocker.args[0]] == ["STORE_IO"]
    assert factory.last.closed == 1
    assert controller.plan is None
    controller.deleteLater()


# --------------------------------------------------------------------------- #
# publishing
# --------------------------------------------------------------------------- #
def test_start_pins_the_entries_of_the_rendered_plan(qtbot, stack, runner) -> None:
    profile_id = activate(stack)
    plan = make_plan(
        upload=("maps/a.bsp", "maps/b.bsp"), skip=("maps/c.bsp",)
    )
    result = make_result(
        plan=plan, jobs=(make_job("maps/a.bsp"), make_job("maps/b.bsp"))
    )
    factory = FakeUploadSessionFactory(plan=plan, result=result)
    controller = UploadController(factory, stack.profiles, runner=runner)

    with qtbot.waitSignal(controller.planReady, timeout=3000):
        controller.refresh()
    with qtbot.waitSignal(controller.finished, timeout=5000) as blocker:
        controller.start()

    assert blocker.args[0] is result
    publish = [call for call in factory.last.calls if call[0] == "publish"][0]
    assert publish[1] == (profile_id, (1, 2))  # only the upload items, not the skip
    assert factory.last.closed == 1
    assert controller.is_running is False
    controller.deleteLater()


def test_start_without_a_plan_lets_the_service_select_the_batch(
    qtbot, stack, runner
) -> None:
    profile_id = activate(stack)
    result = make_result(jobs=(make_job(),))
    factory = FakeUploadSessionFactory(result=result)
    controller = UploadController(factory, stack.profiles, runner=runner)

    with qtbot.waitSignal(controller.finished, timeout=5000):
        controller.start()

    publish = [call for call in factory.last.calls if call[0] == "publish"][0]
    assert publish[1] == (profile_id, None)
    controller.deleteLater()


def test_explicit_entry_ids_override_the_plan(qtbot, stack, runner) -> None:
    profile_id = activate(stack)
    plan = make_plan(upload=("maps/a.bsp",))
    factory = FakeUploadSessionFactory(
        plan=plan, result=make_result(plan=plan, jobs=(make_job(),))
    )
    controller = UploadController(factory, stack.profiles, runner=runner)

    with qtbot.waitSignal(controller.planReady, timeout=3000):
        controller.refresh()
    with qtbot.waitSignal(controller.finished, timeout=5000):
        controller.start([7, 8])

    publish = [call for call in factory.last.calls if call[0] == "publish"][0]
    assert publish[1] == (profile_id, (7, 8))
    controller.deleteLater()


def test_publish_failure_reports_issues_and_the_stable_code(
    qtbot, stack, runner
) -> None:
    activate(stack)
    failure = ValidationFailure((make_issue("UPLOAD_EMPTY_FILE"),))
    factory = FakeUploadSessionFactory(publish_error=failure)
    controller = UploadController(factory, stack.profiles, runner=runner)

    with qtbot.waitSignal(controller.failed, timeout=5000) as failed_blocker, \
            qtbot.waitSignal(controller.errorOccurred, timeout=5000) as issue_blocker:
        controller.start()

    assert failed_blocker.args[0] == "UPLOAD_EMPTY_FILE"
    assert [issue.code for issue in issue_blocker.args[0]] == ["UPLOAD_EMPTY_FILE"]
    assert controller.is_running is False
    assert factory.last.closed == 1
    controller.deleteLater()


def test_start_is_single_flight(qtbot, stack, runner) -> None:
    activate(stack)
    gate = threading.Event()
    factory = FakeUploadSessionFactory(
        result=make_result(jobs=(make_job(),)), publish_gate=gate
    )
    controller = UploadController(factory, stack.profiles, runner=runner)

    controller.start()
    qtbot.waitUntil(
        lambda: bool(factory.sessions) and factory.sessions[0].publish_started.is_set(),
        timeout=3000,
    )
    controller.start()  # ignored: one batch at a time

    with qtbot.waitSignal(controller.finished, timeout=5000):
        gate.set()

    assert len(factory.sessions) == 1
    controller.deleteLater()


# --------------------------------------------------------------------------- #
# cancellation
# --------------------------------------------------------------------------- #
def _start_blocked_batch(
    qtbot, stack, runner, *, cancel_result: bool = True
) -> tuple[UploadController, FakeUploadSessionFactory, Any]:
    activate(stack)
    gate = threading.Event()
    result = make_result(
        jobs=(make_job(state=UploadState.CANCELED),), canceled=True
    )
    factory = FakeUploadSessionFactory(
        result=result, publish_gate=gate, cancel_result=cancel_result
    )
    controller = UploadController(factory, stack.profiles, runner=runner)
    controller.start()
    qtbot.waitUntil(
        lambda: bool(factory.sessions) and factory.sessions[0].publish_started.is_set(),
        timeout=3000,
    )
    return controller, factory, gate


def test_cancel_is_forwarded_and_the_result_reports_canceled(
    qtbot, stack, runner
) -> None:
    controller, factory, gate = _start_blocked_batch(qtbot, stack, runner)
    session = factory.last

    with qtbot.waitSignal(controller.cancelRequested, timeout=3000) as blocker:
        controller.cancel()

    assert blocker.args[0] is True
    assert session.cancel_called.is_set()
    with qtbot.waitSignal(controller.finished, timeout=5000) as finished_blocker:
        gate.set()
    assert finished_blocker.args[0].canceled is True
    controller.deleteLater()


def test_cancel_reports_unsupported_instead_of_pretending(
    qtbot, stack, runner
) -> None:
    controller, factory, gate = _start_blocked_batch(
        qtbot, stack, runner, cancel_result=False
    )

    with qtbot.waitSignal(controller.cancelRequested, timeout=3000) as cancel_blocker, \
            qtbot.waitSignal(controller.errorOccurred, timeout=3000) as issue_blocker:
        controller.cancel()

    assert cancel_blocker.args[0] is False
    assert [issue.code for issue in issue_blocker.args[0]] == [
        UPLOAD_CANCEL_UNSUPPORTED
    ]
    with qtbot.waitSignal(controller.finished, timeout=5000):
        gate.set()
    controller.deleteLater()


def test_cancel_without_a_running_batch_is_a_noop(qtbot, stack, runner) -> None:
    factory = FakeUploadSessionFactory()
    controller = UploadController(factory, stack.profiles, runner=runner)
    seen: list[bool] = []
    controller.cancelRequested.connect(seen.append)

    controller.cancel()

    assert seen == []
    assert factory.sessions == []
    controller.deleteLater()


# --------------------------------------------------------------------------- #
# progress (real frames only)
# --------------------------------------------------------------------------- #
def test_progress_frames_are_forwarded_only_while_a_batch_runs(
    qtbot, stack, runner
) -> None:
    activate(stack)
    gate = threading.Event()
    events = FakeEventSource()
    factory = FakeUploadSessionFactory(
        result=make_result(jobs=(make_job(),)), publish_gate=gate
    )
    controller = UploadController(
        factory, stack.profiles, runner=runner, event_source=events
    )
    seen: list[object] = []
    controller.progress.connect(seen.append)
    frame = publish_progress()

    events.eventReceived.emit(frame)  # idle: never forwarded
    assert seen == []

    controller.start()
    qtbot.waitUntil(
        lambda: bool(factory.sessions) and factory.sessions[0].publish_started.is_set(),
        timeout=3000,
    )
    with qtbot.waitSignal(controller.progress, timeout=3000) as blocker:
        events.eventReceived.emit(frame)
    assert blocker.args[0] is frame

    with qtbot.waitSignal(controller.finished, timeout=5000):
        gate.set()
    controller.deleteLater()


# --------------------------------------------------------------------------- #
# per-job control (pause / resume / cancel) and real job snapshots
# --------------------------------------------------------------------------- #
def _start_batch_with_job_views(
    qtbot, stack, runner, **session_kwargs: Any
) -> tuple[UploadController, FakeUploadSessionFactory, Any]:
    activate(stack)
    gate = threading.Event()
    factory = FakeUploadSessionFactory(
        result=make_result(jobs=(make_job(),)), publish_gate=gate, **session_kwargs
    )
    controller = UploadController(factory, stack.profiles, runner=runner)
    controller.start()
    qtbot.waitUntil(
        lambda: bool(factory.sessions) and factory.sessions[0].publish_started.is_set(),
        timeout=3000,
    )
    return controller, factory, gate


def test_pause_is_forwarded_and_publishes_the_job_snapshot(
    qtbot, stack, runner
) -> None:
    paused = make_job_view(state=UploadState.PAUSED, uploaded_bytes=1024)
    controller, factory, gate = _start_batch_with_job_views(
        qtbot, stack, runner, job_views=(paused,)
    )

    with qtbot.waitSignal(controller.jobsChanged, timeout=3000) as blocker:
        controller.pause("job-1")

    assert blocker.args[0] == (paused,)
    assert ("pause", ("job-1",)) in factory.last.calls
    with qtbot.waitSignal(controller.finished, timeout=5000):
        gate.set()
    controller.deleteLater()


@pytest.mark.parametrize("method", ["resume", "cancel_job"])
def test_resume_and_cancel_job_are_forwarded(qtbot, stack, runner, method) -> None:
    running = make_job_view(state=UploadState.RUNNING)
    controller, factory, gate = _start_batch_with_job_views(
        qtbot, stack, runner, job_views=(running,)
    )

    with qtbot.waitSignal(controller.jobsChanged, timeout=3000) as blocker:
        getattr(controller, method)("job-1")

    assert blocker.args[0] == (running,)
    assert (method, ("job-1",)) in factory.last.calls
    with qtbot.waitSignal(controller.finished, timeout=5000):
        gate.set()
    controller.deleteLater()


def test_job_control_without_a_running_batch_is_a_noop(qtbot, stack, runner) -> None:
    factory = FakeUploadSessionFactory()
    controller = UploadController(factory, stack.profiles, runner=runner)
    snapshots: list[object] = []
    errors: list[object] = []
    controller.jobsChanged.connect(snapshots.append)
    controller.errorOccurred.connect(errors.append)

    controller.pause("job-1")
    controller.resume("job-1")
    controller.cancel_job("job-1")

    assert snapshots == []
    assert errors == []
    assert factory.sessions == []
    controller.deleteLater()


def test_a_vanished_job_reports_upload_job_unknown(qtbot, stack, runner) -> None:
    controller, _factory, gate = _start_batch_with_job_views(
        qtbot, stack, runner, control_error=KeyError("unknown job")
    )

    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker:
        controller.pause("job-gone")

    assert [issue.code for issue in blocker.args[0]] == [UPLOAD_JOB_UNKNOWN]
    with qtbot.waitSignal(controller.finished, timeout=5000):
        gate.set()
    controller.deleteLater()


def test_a_session_without_job_control_reports_unsupported(
    qtbot, stack, runner
) -> None:
    class _LegacySession:
        """A ``PublishSession`` from before per-job control existed."""

        def __init__(self, inner: FakePublishSession) -> None:
            self._inner = inner

        def plan(self, profile_id: int):
            return self._inner.plan(profile_id)

        def publish(self, profile_id: int, entry_ids=None):
            return self._inner.publish(profile_id, entry_ids)

        def cancel(self) -> bool:
            return self._inner.cancel()

        def close(self) -> None:
            self._inner.close()

    activate(stack)
    gate = threading.Event()
    inner = FakePublishSession(
        result=make_result(jobs=(make_job(),)), publish_gate=gate
    )
    legacy = _LegacySession(inner)
    controller = UploadController(lambda _profile_id: legacy, stack.profiles, runner=runner)

    controller.start()
    qtbot.waitUntil(lambda: inner.publish_started.is_set(), timeout=3000)
    with qtbot.waitSignal(controller.errorOccurred, timeout=3000) as blocker:
        controller.pause("job-1")

    assert [issue.code for issue in blocker.args[0]] == [UPLOAD_CONTROL_UNSUPPORTED]
    with qtbot.waitSignal(controller.finished, timeout=5000):
        gate.set()
    controller.deleteLater()


def test_progress_events_trigger_one_throttled_job_snapshot(
    qtbot, stack, runner
) -> None:
    activate(stack)
    gate = threading.Event()
    events = FakeEventSource()
    running = make_job_view(state=UploadState.RUNNING, uploaded_bytes=1024)
    factory = FakeUploadSessionFactory(
        result=make_result(jobs=(make_job(),)),
        publish_gate=gate,
        job_views=(running,),
    )
    controller = UploadController(
        factory, stack.profiles, runner=runner, event_source=events
    )
    # At most 2 Hz, and only while the batch runs.
    assert 0 < JOB_REFRESH_INTERVAL_MS <= 500
    assert controller._job_timer.interval() == JOB_REFRESH_INTERVAL_MS

    controller.start()
    qtbot.waitUntil(
        lambda: bool(factory.sessions) and factory.sessions[0].publish_started.is_set(),
        timeout=3000,
    )
    with qtbot.waitSignal(controller.jobsChanged, timeout=3000) as blocker:
        events.eventReceived.emit(publish_progress())

    assert blocker.args[0] == (running,)
    assert "job_views" in factory.last.call_names()
    with qtbot.waitSignal(controller.finished, timeout=5000):
        gate.set()
    controller.deleteLater()


# --------------------------------------------------------------------------- #
# threading contract
# --------------------------------------------------------------------------- #
def test_finished_runs_on_the_gui_thread(qtbot, stack, runner) -> None:
    activate(stack)
    factory = FakeUploadSessionFactory(result=make_result(jobs=(make_job(),)))
    controller = UploadController(factory, stack.profiles, runner=runner)
    main_thread = QCoreApplication.instance().thread()
    seen: list[QThread] = []
    controller.finished.connect(lambda _result: seen.append(QThread.currentThread()))

    with qtbot.waitSignal(controller.finished, timeout=5000):
        controller.start()

    assert seen and all(thread is main_thread for thread in seen)
    controller.deleteLater()


def test_busy_flag_frames_the_batch(qtbot, stack, runner) -> None:
    activate(stack)
    factory = FakeUploadSessionFactory(result=make_result(jobs=(make_job(),)))
    controller = UploadController(factory, stack.profiles, runner=runner)
    states: list[bool] = []
    controller.busyChanged.connect(states.append)

    with qtbot.waitSignal(controller.finished, timeout=5000):
        controller.start()

    qtbot.waitUntil(lambda: states and states[-1] is False, timeout=3000)
    assert states[0] is True
    assert controller.pending == 0
    controller.deleteLater()


# --------------------------------------------------------------------------- #
# layering gates for the modules written here
# --------------------------------------------------------------------------- #
def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            modules.add(node.module)
    return modules


@pytest.mark.parametrize(
    "path",
    [
        UI_ROOT / "controllers" / "upload_controller.py",
        SRC / "bucket_publisher" / "application" / "publish_session.py",
    ],
)
def test_new_modules_import_no_backends_or_infrastructure(path: Path) -> None:
    forbidden_roots = {
        "boto3",
        "botocore",
        "sqlite3",
        "tomlkit",
        "dotenv",
    }
    modules = _imported_modules(path)
    offenders = [
        module
        for module in modules
        if module.split(".")[0] in forbidden_roots
        or module.startswith(
            ("bucket_publisher.infrastructure", "bucket_publisher.plugins")
        )
    ]
    assert not offenders, f"{path.name} -> {offenders}"
    # The application-layer protocol stays Qt-free; the controller may use
    # QtCore only (QObject/Signal), never a widget module.
    assert not [module for module in modules if module.startswith("PySide6.QtWidgets")]
    assert not [module for module in modules if module.startswith("PySide6.QtGui")]
    if path.name == "publish_session.py":
        assert not [module for module in modules if module.startswith("PySide6")]


def test_controller_is_widget_free() -> None:
    """Controllers speak QtCore signals only: never QtWidgets/QtGui."""
    path = UI_ROOT / "controllers" / "upload_controller.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    offenders: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            offenders.extend(
                alias.name
                for alias in node.names
                if alias.name.startswith(("PySide6.QtWidgets", "PySide6.QtGui"))
            )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module.startswith(("PySide6.QtWidgets", "PySide6.QtGui")):
                offenders.append(module)
    assert not offenders, offenders
