"""Annotation decorators.

Every decorator attaches an immutable marker to the decorated object and
returns the object unchanged.  Nothing is registered globally, so importing a
module twice (or importing a module full of annotations in tests) cannot leak
state between runs: the collector, not the import, builds the registry.

The public names are frozen; see ``gui_recon/__init__.py``.
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, TypeVar

from .model import (
    COMPONENT_KINDS,
    CRUD_OPS,
    Action,
    Capability,
    Component,
    Crud,
    Entity,
    FSM,
    Link,
    Transition,
)

T = TypeVar("T")

MARKER_ATTR = "__gui_recon_markers__"


def _source(obj: Any) -> str:
    module = getattr(obj, "__module__", "") or ""
    qualname = getattr(obj, "__qualname__", None) or getattr(obj, "__name__", "")
    return f"{module}.{qualname}".strip(".")


def _attach(obj: T, marker: Any) -> T:
    markers = list(getattr(obj, MARKER_ATTR, ()))
    markers.append(marker)
    try:
        setattr(obj, MARKER_ATTR, markers)
    except (AttributeError, TypeError) as exc:  # pragma: no cover - defensive
        raise TypeError(
            f"gui_recon: cannot attach annotation to {obj!r} ({exc})"
        ) from exc
    return obj


def _as_tuple(values: Iterable[str] | None) -> tuple[str, ...] | None:
    if values is None:
        return None
    return tuple(str(value) for value in values)


def entity(
    name: str,
    *,
    table: str | None = None,
    description: str = "",
) -> Callable[[T], T]:
    """Declare a CRUD-bearing entity.

    Example::

        @entity("Order", table="orders")
        class Order: ...
    """

    if not isinstance(name, str) or not name.strip():
        raise ValueError("entity name must be a non-empty string")

    def decorator(obj: T) -> T:
        return _attach(
            obj,
            Entity(name=name, table=table, description=description, source=_source(obj)),
        )

    return decorator


def crud(
    *,
    entity: str,
    op: str,
    waived_reason: str | None = None,
) -> Callable[[T], T]:
    """Declare that the decorated handler implements ``entity``/``op``.

    ``op`` is one of ``C``/``R``/``U``/``D``.  ``waived_reason`` marks an
    operation that is deliberately not implemented; it downgrades the missing
    operation to a warning instead of an error.
    """

    if not isinstance(entity, str) or not entity.strip():
        raise ValueError("crud entity must be a non-empty string")
    normalised = str(op).upper()
    if normalised not in CRUD_OPS:
        raise ValueError(f"crud op must be one of {CRUD_OPS}, got {op!r}")
    if waived_reason is not None and not str(waived_reason).strip():
        raise ValueError("waived_reason must be a non-empty string when provided")

    def decorator(obj: T) -> T:
        return _attach(
            obj,
            Crud(
                entity=entity,
                op=normalised,
                handler=_source(obj),
                waived_reason=waived_reason,
                source=_source(obj),
            ),
        )

    return decorator


def component(
    name: str,
    *,
    kind: str = "other",
    title: str = "",
    description: str = "",
) -> Callable[[T], T]:
    """Declare a functional component (view, service, module, or other)."""

    if not isinstance(name, str) or not name.strip():
        raise ValueError("component name must be a non-empty string")
    if kind not in COMPONENT_KINDS:
        raise ValueError(f"component kind must be one of {COMPONENT_KINDS}, got {kind!r}")

    def decorator(obj: T) -> T:
        return _attach(
            obj,
            Component(
                name=name,
                kind=kind,
                title=title,
                description=description,
                source=_source(obj),
            ),
        )

    return decorator


def screen(name: str, *, title: str = "", description: str = "") -> Callable[[T], T]:
    """Alias for ``@component(name, kind="view")`` (kept for GUI code)."""

    return component(name, kind="view", title=title, description=description)


def action(
    name: str,
    *,
    component: str | None = None,
    entity: str | None = None,
    op: str | None = None,
    screen: str | None = None,
) -> Callable[[T], T]:
    """Declare a component action; ``screen=`` is accepted as a component alias."""

    if not isinstance(name, str) or not name.strip():
        raise ValueError("action name must be a non-empty string")
    if component is not None and screen is not None:
        raise TypeError("pass either component= or screen=, not both")
    component_name = component if component is not None else screen
    normalised_op = None if op is None else str(op).upper()
    if normalised_op is not None and normalised_op not in CRUD_OPS:
        raise ValueError(f"action op must be one of {CRUD_OPS}, got {op!r}")

    def decorator(obj: T) -> T:
        return _attach(
            obj,
            Action(
                name=name,
                component=component_name,
                entity=entity,
                op=normalised_op,
                handler=_source(obj),
                source=_source(obj),
            ),
        )

    return decorator


def fsm(
    name: str,
    *,
    initial: str,
    states: Iterable[str] | None = None,
    terminal: Iterable[str] | None = None,
    description: str = "",
) -> Callable[[T], T]:
    """Declare a state machine.

    ``states`` may be omitted; the collector derives it from the transition
    sources and destinations.  ``initial`` is always required.
    """

    if not isinstance(name, str) or not name.strip():
        raise ValueError("fsm name must be a non-empty string")
    if not isinstance(initial, str) or not initial.strip():
        raise ValueError("fsm initial state must be a non-empty string")
    declared = _as_tuple(states)
    terminal_states = _as_tuple(terminal) or ()

    def decorator(obj: T) -> T:
        return _attach(
            obj,
            FSM(
                name=name,
                initial=initial,
                declared_states=declared,
                terminal=terminal_states,
                description=description,
                source=_source(obj),
            ),
        )

    return decorator


def transition(
    event: str,
    *,
    src: str,
    dst: str,
    action: str | None = None,
) -> Callable[[T], T]:
    """Declare one transition on an ``@fsm``-decorated class method."""

    for label, value in (("event", event), ("src", src), ("dst", dst)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"transition {label} must be a non-empty string")

    def decorator(obj: T) -> T:
        return _attach(
            obj,
            Transition(
                event=event,
                src=src,
                dst=dst,
                action=action,
                handler=_source(obj),
            ),
        )

    return decorator


def link(src: str, dst: str, *, description: str = "") -> Callable[[T], T]:
    """Link ``<fsm>.<event>`` in one FSM to ``<fsm>.<event>`` in another."""

    for label, value in (("src", src), ("dst", dst)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"link {label} must be a non-empty string")

    def decorator(obj: T) -> T:
        return _attach(
            obj,
            Link(src=src, dst=dst, description=description, handler=_source(obj)),
        )

    return decorator


def capability(
    name: str,
    *,
    provides: Iterable[str] = (),
    description: str = "",
) -> Callable[[T], T]:
    """Declare a capability bundle; ``provides`` tokens are compared for overlap."""

    if not isinstance(name, str) or not name.strip():
        raise ValueError("capability name must be a non-empty string")
    tokens = tuple(str(token) for token in provides)

    def decorator(obj: T) -> T:
        return _attach(
            obj,
            Capability(
                name=name,
                provides=tokens,
                description=description,
                source=_source(obj),
            ),
        )

    return decorator


__all__ = [
    "MARKER_ATTR",
    "action",
    "capability",
    "component",
    "crud",
    "entity",
    "fsm",
    "link",
    "screen",
    "transition",
]
