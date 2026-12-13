from __future__ import annotations

from gui_recon.model import Action, Crud, Entity
from tests.support import by_code, check, codes, registry


def _complete_order_crud() -> list[Crud]:
    return [
        Crud(entity="Order", op=op, handler=f"handlers.order_{op}")
        for op in "CRUD"
    ]


def test_complete_crud_is_green() -> None:
    issues = check(
        registry(entities=[Entity("Order")], cruds=_complete_order_crud())
    )
    assert codes(issues) == set()


def test_missing_crud_operation_is_an_error() -> None:
    issues = check(
        registry(
            entities=[Entity("Order")],
            cruds=[
                Crud(entity="Order", op="C", handler="handlers.create"),
                Crud(entity="Order", op="R", handler="handlers.read"),
            ],
        )
    )
    missing = by_code(issues, "CRUD_MISSING_OP")
    assert {issue.subject for issue in missing} == {
        "entity:Order/U",
        "entity:Order/D",
    }
    assert all(issue.severity.value == "error" for issue in missing)


def test_waived_operation_is_a_warning_not_an_error() -> None:
    issues = check(
        registry(
            entities=[Entity("Order")],
            cruds=[
                Crud(entity="Order", op="C", handler="handlers.create"),
                Crud(entity="Order", op="R", handler="handlers.read"),
                Crud(entity="Order", op="U", handler="handlers.update"),
                Crud(
                    entity="Order",
                    op="D",
                    handler="handlers.delete",
                    waived_reason="orders are never deleted",
                ),
            ],
        )
    )
    waived = by_code(issues, "CRUD_WAIVED")
    assert len(waived) == 1
    assert waived[0].severity.value == "warning"
    assert "entity:Order/D" not in {
        issue.subject for issue in by_code(issues, "CRUD_MISSING_OP")
    }


def test_orphan_action_without_entity_is_an_error() -> None:
    issues = check(
        registry(
            entities=[Entity("Order")],
            cruds=_complete_order_crud(),
            actions=[Action("orders.create", op="C", handler="handlers.click")],
        )
    )
    assert by_code(issues, "CRUD_ORPHAN_ACTION")


def test_orphan_action_without_crud_handler_is_an_error() -> None:
    issues = check(
        registry(
            entities=[Entity("Order")],
            cruds=[
                Crud(entity="Order", op="C", handler="handlers.create"),
                Crud(entity="Order", op="R", handler="handlers.read"),
                Crud(entity="Order", op="U", handler="handlers.update"),
            ],
            actions=[
                Action(
                    "orders.archive",
                    component=None,
                    entity="Order",
                    op="D",
                    handler="handlers.archive",
                )
            ],
        )
    )
    assert by_code(issues, "CRUD_ORPHAN_ACTION")


def test_action_referencing_unknown_entity_is_an_orphan() -> None:
    issues = check(
        registry(
            entities=[Entity("Order")],
            cruds=_complete_order_crud(),
            actions=[
                Action("ghost.create", entity="Ghost", op="C", handler="handlers.ghost")
            ],
        )
    )
    assert by_code(issues, "CRUD_ORPHAN_ACTION")


def test_duplicate_handler_is_a_warning() -> None:
    cruds = _complete_order_crud()
    cruds.append(Crud(entity="Order", op="C", handler="handlers.second_create"))
    issues = check(registry(entities=[Entity("Order")], cruds=cruds))
    duplicates = by_code(issues, "CRUD_DUPLICATE_HANDLER")
    assert duplicates
    assert duplicates[0].severity.value == "warning"


def test_shared_handler_is_reported_as_info() -> None:
    cruds = [
        Crud(entity="Order", op="R", handler="handlers.read"),
        Crud(entity="Order", op="U", handler="handlers.read"),
        Crud(entity="Order", op="C", handler="handlers.create"),
        Crud(entity="Order", op="D", handler="handlers.delete"),
    ]
    issues = check(registry(entities=[Entity("Order")], cruds=cruds))
    shared = by_code(issues, "CRUD_SHARED_HANDLER")
    assert shared
    assert shared[0].severity.value == "info"


def test_service_module_crud_needs_no_component() -> None:
    """A pure backend project: entity + CRUD + no view must be green."""

    issues = check(
        registry(entities=[Entity("Order")], cruds=_complete_order_crud())
    )
    assert not [issue for issue in issues if issue.severity.value != "info"]
    assert "CRUD_MISSING_OP" not in codes(issues)
