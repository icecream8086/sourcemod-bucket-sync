from __future__ import annotations

import pytest

from gui_recon import action, component, crud, entity, fsm, transition
from gui_recon.collector import (
    Collector,
    PythonImportCollector,
    collect_objects,
)


def test_collects_generic_backend_example() -> None:
    registry = PythonImportCollector(["examples.generic_order.app"]).collect()

    assert registry.modules == ["examples.generic_order.app"]
    assert set(registry.entities) == {"Order"}
    assert registry.entities["Order"].table == "orders"
    assert registry.components["orders"].kind == "service"
    assert {(spec.entity, spec.op) for spec in registry.cruds} == {
        ("Order", op) for op in "CRUD"
    }
    assert set(registry.fsms) == {"order", "payment"}
    assert [(link.src, link.dst) for link in registry.links] == [
        ("payment.capture", "order.ship")
    ]
    assert registry.capabilities["order-crud"].provides == (
        "Order:C",
        "Order:R",
        "Order:U",
        "Order:D",
    )

    order = registry.fsms["order"]
    assert order.initial == "created"
    assert order.terminal == ("delivered", "canceled")
    assert order.events == ("cancel", "deliver", "pay", "ship")
    assert all(edge.fsm == "order" for edge in order.transitions)
    pay = next(edge for edge in order.transitions if edge.event == "pay")
    assert pay.action == "orders.pay"
    assert pay.handler.endswith("OrderFsm.pay")


def test_collects_publisher_gui_example() -> None:
    registry = PythonImportCollector(
        ["examples.publisher_entry_upload.app"]
    ).collect()

    assert set(registry.screens) == {"entries", "upload"}
    assert all(screen.kind == "view" for screen in registry.screens.values())
    assert set(registry.entities) == {"MapEntry", "BucketProfile"}
    assert len(registry.cruds) == 8
    assert {
        "entries.create",
        "entries.update",
        "entries.delete",
        "entries.mark_uploaded",
        "upload.start",
    } <= set(registry.actions)
    assert registry.actions["entries.create"].handler.endswith(
        "EntriesView.on_create"
    )
    assert len(registry.fsms["upload"].transitions) == 5
    assert [(link.src, link.dst) for link in registry.links] == [
        ("upload.completed", "entry_lifecycle.mark_uploaded")
    ]


def test_fsm_states_are_derived_when_omitted() -> None:
    @fsm("derived", initial="b")
    class Derived:
        @transition("go", src="b", dst="c")
        def go(self) -> None: ...

        @transition("back", src="c", dst="b")
        def back(self) -> None: ...

    registry = collect_objects([Derived])
    assert registry.fsms["derived"].declared_states is None
    assert registry.fsms["derived"].states == ("b", "c")


def test_same_object_scanned_twice_is_counted_once() -> None:
    @fsm("once", initial="a")
    class Once:
        @transition("go", src="a", dst="b")
        def go(self) -> None: ...

    registry = collect_objects([Once, Once])
    assert len(registry.fsm_occurrences["once"]) == 1


def test_collection_is_repeatable_without_global_state() -> None:
    collector = PythonImportCollector(["examples.generic_order.app"])
    first = collector.collect()
    second = collector.collect()
    assert len(first.cruds) == len(second.cruds)
    assert len(first.actions) == len(second.actions)
    assert len(first.links) == len(second.links)


def test_duplicate_declarations_are_kept_as_occurrences() -> None:
    registry = PythonImportCollector(
        ["examples.publisher_entry_upload.broken"]
    ).collect()
    assert len(registry.entity_occurrences["MapEntry"]) == 2
    assert len(registry.component_occurrences["settings"]) == 2
    assert registry.entities["MapEntry"] is not None


def test_python_import_collector_satisfies_protocol() -> None:
    collector = PythonImportCollector(["examples.generic_order.app"])
    assert isinstance(collector, Collector)


def test_decorator_validation() -> None:
    with pytest.raises(ValueError):
        crud(entity="Order", op="X")
    with pytest.raises(ValueError):
        component("x", kind="screen")
    with pytest.raises(TypeError):
        action("x.y", component="a", screen="b")
    with pytest.raises(TypeError):
        fsm("missing_initial")  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        entity("")


def test_entity_marks_are_attached_without_global_registry() -> None:
    @entity("Local", table="local")
    class Local:
        ...

    @crud(entity="Local", op="C")
    def create_local() -> None:
        ...

    registry = collect_objects([Local, create_local])
    assert registry.entities["Local"].table == "local"
    assert registry.cruds[0].op == "C"
