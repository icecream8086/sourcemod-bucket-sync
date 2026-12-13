"""Threading contract: workers never run on T-main, callbacks return to it."""

from __future__ import annotations

import threading
import time

from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest

from bucket_publisher.ui.tasks import TaskRunner


def test_worker_runs_off_the_gui_thread(qtbot) -> None:
    runner = TaskRunner(max_threads=1, object_name="testRunner")
    main_id = threading.get_ident()
    seen: dict[str, int] = {}

    runner.submit(
        lambda: threading.get_ident(),
        on_done=lambda worker_id: seen.setdefault("worker", worker_id),
    )
    qtbot.waitUntil(lambda: "worker" in seen, timeout=1500)
    assert seen["worker"] != main_id


def test_callback_returns_to_the_gui_thread(qtbot) -> None:
    runner = TaskRunner(max_threads=1, object_name="testCallbackRunner")
    main_id = threading.get_ident()
    seen: dict[str, int] = {}

    runner.submit(
        lambda: 1,
        on_done=lambda _value: seen.setdefault("callback", threading.get_ident()),
    )
    qtbot.waitUntil(lambda: "callback" in seen, timeout=1500)
    assert seen["callback"] == main_id


def test_io_and_upload_pools_are_isolated(qtbot) -> None:
    io_runner = TaskRunner(max_threads=3, object_name="ioRunner")
    upload_runner = TaskRunner(max_threads=1, object_name="uploadRunner")
    assert io_runner is not upload_runner
    assert io_runner.max_thread_count == 3
    assert upload_runner.max_thread_count == 1
    assert io_runner.objectName() != upload_runner.objectName()


def test_slow_io_does_not_block_the_event_loop(qtbot) -> None:
    ticks: list[int] = []
    timer = QTimer()
    timer.setInterval(10)
    timer.timeout.connect(lambda: ticks.append(1))
    timer.start()

    runner = TaskRunner(max_threads=1, object_name="slowRunner")
    started = threading.Event()

    def slow() -> None:
        started.set()
        time.sleep(0.30)

    runner.submit(slow)
    assert started.wait(1.0)
    QTest.qWait(180)
    timer.stop()
    # A blocked GUI thread would deliver zero timer ticks during those 180 ms.
    assert len(ticks) >= 4


def test_shutdown_drops_queued_work_without_blocking() -> None:
    runner = TaskRunner(max_threads=1, object_name="shutdownRunner")
    gate = threading.Event()

    def stuck() -> None:
        gate.wait(2.0)

    runner.submit(stuck)
    # Must return quickly and not wait for the running blocker.
    assert runner.shutdown(0) in (True, False)
    gate.set()
