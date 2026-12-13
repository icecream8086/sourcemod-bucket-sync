"""EventBus + EventPump: thread safety, type filtering, and delivery on T-main."""

from __future__ import annotations

import threading

import pytest

from bucket_publisher.domain.events import EntryChanged, JobProgress, LocaleChanged
from bucket_publisher.infrastructure.events.inproc_bus import InprocEventBus
from bucket_publisher.ui.event_pump import EventPump


def _progress(job_id: str = "job-1") -> JobProgress:
    return JobProgress(job_id=job_id, entry_id=1, key="maps/a.vpk", uploaded_bytes=1, total_bytes=2)


def _locale(locale: str = "en-US") -> LocaleChanged:
    return LocaleChanged(locale=locale)


def _entry_changed(entry_id: int = 1) -> EntryChanged:
    return EntryChanged(entry_id=entry_id, profile_id=1, change="created", revision=1)


def test_publish_then_drain_same_thread() -> None:
    bus = InprocEventBus()
    seen: list[object] = []
    bus.subscribe(LocaleChanged, seen.append)

    bus.publish(_locale())
    assert bus.pending() == 1
    assert bus.published_count() == 1
    assert bus.drain() == 1
    assert seen == [_locale()]
    assert bus.pending() == 0


def test_publish_from_worker_thread() -> None:
    bus = InprocEventBus()
    seen: list[object] = []
    bus.subscribe(object, seen.append)

    events = [_progress("a"), _progress("b"), _progress("c")]

    def worker() -> None:
        for event in events:
            bus.publish(event)

    thread = threading.Thread(target=worker, name="T-worker-test")
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive()

    delivered = bus.drain()
    assert delivered == 3
    assert [event.job_id for event in seen] == ["a", "b", "c"]


def test_type_subscription_filters() -> None:
    bus = InprocEventBus()
    progress: list[object] = []
    wildcard: list[object] = []
    bus.subscribe(JobProgress, progress.append)
    bus.subscribe(object, wildcard.append)

    bus.publish(_progress())
    bus.publish(_locale())
    bus.publish(_entry_changed())
    bus.drain()

    assert len(progress) == 1
    assert len(wildcard) == 3


def test_no_subscriber_does_not_crash() -> None:
    bus = InprocEventBus()
    bus.publish(_progress())
    bus.publish(_locale())
    assert bus.drain() == 2


def test_drain_honours_batch_limit() -> None:
    bus = InprocEventBus()
    seen: list[object] = []
    bus.subscribe(LocaleChanged, seen.append)
    for index in range(5):
        bus.publish(_locale(str(index)))

    assert bus.drain(limit=2) == 2
    assert len(seen) == 2
    assert bus.drain(limit=10) == 3
    assert len(seen) == 5


def test_unsubscribe_and_double_cancel() -> None:
    bus = InprocEventBus()
    seen: list[object] = []
    subscription = bus.subscribe(LocaleChanged, seen.append)
    subscription.cancel()
    subscription.cancel()

    bus.publish(_locale())
    bus.drain()
    assert seen == []


def test_handler_exception_is_isolated() -> None:
    bus = InprocEventBus()
    seen: list[object] = []

    def boom(_event: object) -> None:
        raise RuntimeError("handler failure")

    bus.subscribe(LocaleChanged, boom)
    bus.subscribe(LocaleChanged, seen.append)

    bus.publish(_locale())
    assert bus.drain() == 1
    assert len(seen) == 1


def test_subscribers_run_on_the_draining_thread(qtbot) -> None:
    """A worker publishes; the handler must run on the main thread (the pump's)."""
    bus = InprocEventBus()
    threads: list[threading.Thread] = []
    bus.subscribe(LocaleChanged, lambda _event: threads.append(threading.current_thread()))

    worker = threading.Thread(target=lambda: bus.publish(_locale()), name="T-worker-test")
    worker.start()
    worker.join(timeout=5)

    bus.drain()
    assert threads and threads[0] is threading.main_thread()


@pytest.mark.parametrize("interval", [10, 50])
def test_pump_delivers_worker_events_to_qt(qtbot, interval: int) -> None:
    bus = InprocEventBus()
    pump = EventPump(bus, interval_ms=interval)
    received: list[object] = []
    pump.eventReceived.connect(received.append)
    pump.start()
    assert pump.is_running()

    def worker() -> None:
        bus.publish(_locale("en-US"))
        bus.publish(_progress("job-42"))

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=5)

    qtbot.waitUntil(lambda: len(received) == 2, timeout=3000)
    pump.stop()
    assert not pump.is_running()
    assert {type(event) for event in received} == {LocaleChanged, JobProgress}
    assert pump.delivered == 2


def test_pump_stop_prevents_further_delivery(qtbot) -> None:
    bus = InprocEventBus()
    pump = EventPump(bus, interval_ms=10)
    received: list[object] = []
    pump.eventReceived.connect(received.append)
    pump.start()
    pump.stop()

    bus.publish(_locale())
    qtbot.wait(80)
    assert received == []
    assert pump.pump_once() == 1
    assert len(received) == 1
