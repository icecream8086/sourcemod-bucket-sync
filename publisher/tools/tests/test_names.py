from __future__ import annotations

from gui_recon.collector import RegistryBuilder
from gui_recon.model import Action, Component, Crud, Entity, FSM
from tests.support import by_code, check, codes, make_fsm, registry


def test_duplicate_entity_name_is_an_error() -> None:
    builder = RegistryBuilder()
    builder.add_entity(Entity("Order", source="a.Order"))
    builder.add_entity(Entity("Order", source="b.Order"))
    issues = check(builder.build())
    duplicates = by_code(issues, "NAME_DUPLICATE")
    assert len(duplicates) == 1
    assert duplicates[0].subject == "entity:Order"


def test_duplicate_component_name_is_an_error() -> None:
    builder = RegistryBuilder()
    builder.add_component(Component("entries", kind="view", source="a"))
    builder.add_component(Component("entries", kind="view", source="b"))
    issues = check(builder.build())
    assert "NAME_DUPLICATE" in codes(issues)


def test_duplicate_state_in_one_fsm_is_an_error() -> None:
    spec = make_fsm(
        "m", "a", states=("a", "a", "b"), edges=[("go", "a", "b")]
    )
    issues = check(registry(fsms=[spec]))
    duplicates = by_code(issues, "NAME_DUPLICATE")
    assert duplicates and duplicates[0].subject == "fsm:m:state:a"


def test_bad_action_name_pattern_is_a_warning() -> None:
    issues = check(registry(actions=[Action("broken", handler="h")]))
    bad = by_code(issues, "NAME_BAD_ACTION")
    assert bad and bad[0].severity.value == "warning"


def test_action_name_must_start_with_its_component() -> None:
    issues = check(
        registry(
            components=[Component("orders", kind="service")],
            actions=[
                Action(
                    "payments.create",
                    component="orders",
                    handler="h",
                )
            ],
        )
    )
    assert "NAME_BAD_ACTION" in codes(issues)


def test_action_with_unknown_component_is_an_error() -> None:
    issues = check(
        registry(actions=[Action("ghost.create", component="ghost", handler="h")])
    )
    assert "NAME_UNKNOWN_REF" in codes(issues)


def test_crud_and_action_with_unknown_entity_are_errors() -> None:
    issues = check(
        registry(
            cruds=[Crud(entity="Ghost", op="C", handler="h")],
            actions=[Action("ghost.create", entity="Ghost", op="C", handler="h")],
        )
    )
    refs = by_code(issues, "NAME_UNKNOWN_REF")
    assert len(refs) >= 2


def test_similar_component_names_are_an_info() -> None:
    issues = check(
        registry(
            components=[
                Component("entries", kind="view"),
                Component("entries2", kind="view"),
            ]
        )
    )
    similar = by_code(issues, "NAME_SIMILAR")
    assert similar
    assert similar[0].severity.value == "info"


def test_custom_action_pattern_is_respected() -> None:
    target = registry(
        components=[Component("svc", kind="service")],
        actions=[Action("svc.run", component="svc", handler="h")],
    )
    assert "NAME_BAD_ACTION" not in codes(
        check(target, action_pattern=r"^svc\.[a-z]+$")
    )
    assert "NAME_BAD_ACTION" in codes(
        check(
            registry(
                components=[Component("svc", kind="service")],
                actions=[Action("svc.Run", component="svc", handler="h")],
            ),
            action_pattern=r"^svc\.[a-z]+$",
        )
    )


def test_view_projects_get_no_missing_screen_issue() -> None:
    """A backend project has no view components and must not be nagged."""

    issues = check(
        registry(
            entities=[Entity("Order")],
            cruds=[
                Crud(entity="Order", op=op, handler=f"h{op}") for op in "CRUD"
            ],
            components=[Component("orders", kind="service")],
            actions=[Action("orders.create", component="orders", handler="h")],
        )
    )
    assert not [issue for issue in issues if issue.severity.value == "error"]
    assert "missing screen" not in " ".join(issue.message for issue in issues).lower()
