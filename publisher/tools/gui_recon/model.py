"""Immutable data model for everything gui-recon collects.

The model has no dependency on the collector, the checks, or Z3: it is the
contract between them.  ``Component`` replaces the earlier GUI-only
``Screen`` concept; ``screen`` remains as a view-kind convenience.
"""

from __future__ import annotations

from dataclasses import dataclass, field

CRUD_OPS: tuple[str, ...] = ("C", "R", "U", "D")
COMPONENT_KINDS: tuple[str, ...] = ("view", "service", "module", "other")


@dataclass(frozen=True, slots=True)
class Entity:
    """A domain entity that is expected to expose C/R/U/D capabilities."""

    name: str
    table: str | None = None
    description: str = ""
    source: str = ""


@dataclass(frozen=True, slots=True)
class Crud:
    """One declared CRUD handler for ``entity``/``op``."""

    entity: str
    op: str
    handler: str
    waived_reason: str | None = None
    source: str = ""


@dataclass(frozen=True, slots=True)
class Component:
    """A UI view, service, module, or other functional component.

    ``kind`` selects the action-name convention in the naming checks.  There is
    deliberately no requirement that a project contains any view.
    """

    name: str
    kind: str = "other"
    title: str = ""
    description: str = ""
    source: str = ""


# Backwards-compatible alias: a Screen is a Component of kind "view".
Screen = Component


@dataclass(frozen=True, slots=True)
class Action:
    """A user- or caller-facing operation exposed by a component."""

    name: str
    component: str | None = None
    entity: str | None = None
    op: str | None = None
    handler: str = ""
    source: str = ""


@dataclass(frozen=True, slots=True)
class Transition:
    """A single FSM edge.  ``fsm`` is filled in by the collector."""

    event: str
    src: str
    dst: str
    action: str | None = None
    fsm: str = ""
    handler: str = ""


@dataclass
class FSM:
    """A finite state machine declaration plus its transitions."""

    name: str
    initial: str
    declared_states: tuple[str, ...] | None = None
    terminal: tuple[str, ...] = ()
    description: str = ""
    transitions: list[Transition] = field(default_factory=list)
    source: str = ""

    @property
    def states(self) -> tuple[str, ...]:
        """Declared states, or the states implied by the transitions.

        Duplicates in the declaration are preserved here for the naming check;
        consumers that need a set should call :meth:`state_set`.  Derived states
        are always deterministic: initial first, then sorted discoveries.
        """
        if self.declared_states is not None:
            return self.declared_states
        ordered: list[str] = [self.initial]
        for transition in self.transitions:
            for state in (transition.src, transition.dst):
                if state not in ordered:
                    ordered.append(state)
        return tuple(ordered)

    @property
    def state_set(self) -> frozenset[str]:
        return frozenset(self.states)

    @property
    def events(self) -> tuple[str, ...]:
        return tuple(sorted({transition.event for transition in self.transitions}))


@dataclass(frozen=True, slots=True)
class Link:
    """A cross-FSM link: event ``A.src`` triggers event ``A.dst``."""

    src: str
    dst: str
    description: str = ""
    handler: str = ""


@dataclass(frozen=True, slots=True)
class Capability:
    """A named set of provided capability tokens, e.g. ``"Order:C"``."""

    name: str
    provides: tuple[str, ...] = ()
    description: str = ""
    source: str = ""
