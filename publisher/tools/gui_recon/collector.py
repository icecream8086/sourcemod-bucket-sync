"""Collector abstraction and the default Python-import implementation.

The annotation API is intentionally independent from *how* annotations are
found.  A collector only has to return a :class:`Registry`:

* :class:`PythonImportCollector` imports modules and scans runtime markers
  (the MVP backend);
* future backends (AST scan, TOML/Qt Designer descriptor, C++ header parser)
  can implement :class:`Collector` without touching the checks or the CLI.
"""

from __future__ import annotations

import importlib
import inspect
import types
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Protocol, Sequence, runtime_checkable

from . import annotations
from .model import (
    Action,
    Capability,
    Component,
    Crud,
    Entity,
    FSM,
    Link,
    Transition,
)


@dataclass
class Registry:
    """Everything the checks need, in deterministic name-keyed form."""

    modules: list[str] = field(default_factory=list)
    entities: dict[str, Entity] = field(default_factory=dict)
    entity_occurrences: dict[str, list[Entity]] = field(default_factory=dict)
    cruds: list[Crud] = field(default_factory=list)
    components: dict[str, Component] = field(default_factory=dict)
    component_occurrences: dict[str, list[Component]] = field(default_factory=dict)
    actions: dict[str, Action] = field(default_factory=dict)
    action_occurrences: dict[str, list[Action]] = field(default_factory=dict)
    fsms: dict[str, FSM] = field(default_factory=dict)
    fsm_occurrences: dict[str, list[FSM]] = field(default_factory=dict)
    links: list[Link] = field(default_factory=list)
    capabilities: dict[str, Capability] = field(default_factory=dict)
    capability_occurrences: dict[str, list[Capability]] = field(default_factory=dict)
    orphan_transitions: list[Transition] = field(default_factory=list)

    @property
    def screens(self) -> dict[str, Component]:
        """View-kind components.  Empty is a valid registry, not an error."""

        return {
            name: component
            for name, component in self.components.items()
            if component.kind == "view"
        }

    def entity(self, name: str) -> Entity | None:
        return self.entities.get(name)

    def component(self, name: str) -> Component | None:
        return self.components.get(name)

    def fsm(self, name: str) -> FSM | None:
        return self.fsms.get(name)


@dataclass
class RegistryBuilder:
    """Accumulates specs; used by collectors and by tests."""

    registry: Registry = field(default_factory=Registry)
    _seen: set[int] = field(default_factory=set, repr=False)

    # -- public adders -----------------------------------------------------
    def add_module(self, name: str) -> None:
        if name not in self.registry.modules:
            self.registry.modules.append(name)

    def add_entity(self, spec: Entity) -> None:
        self.registry.entity_occurrences.setdefault(spec.name, []).append(spec)
        self.registry.entities.setdefault(spec.name, spec)

    def add_crud(self, spec: Crud) -> None:
        self.registry.cruds.append(spec)

    def add_component(self, spec: Component) -> None:
        self.registry.component_occurrences.setdefault(spec.name, []).append(spec)
        self.registry.components.setdefault(spec.name, spec)

    def add_action(self, spec: Action) -> None:
        self.registry.action_occurrences.setdefault(spec.name, []).append(spec)
        self.registry.actions.setdefault(spec.name, spec)

    def add_fsm(self, spec: FSM) -> None:
        self.registry.fsm_occurrences.setdefault(spec.name, []).append(spec)
        self.registry.fsms.setdefault(spec.name, spec)

    def add_link(self, spec: Link) -> None:
        self.registry.links.append(spec)

    def add_capability(self, spec: Capability) -> None:
        self.registry.capability_occurrences.setdefault(spec.name, []).append(spec)
        self.registry.capabilities.setdefault(spec.name, spec)

    def add_orphan_transition(self, spec: Transition) -> None:
        self.registry.orphan_transitions.append(spec)

    # -- marker scanning ---------------------------------------------------
    def scan(self, obj: Any) -> None:
        """Scan ``obj`` (and, for classes, its members) for markers."""

        if obj is None or isinstance(obj, types.ModuleType):
            return
        if id(obj) in self._seen:
            return
        self._seen.add(id(obj))

        markers = tuple(getattr(obj, annotations.MARKER_ATTR, ()))
        fsm_spec: FSM | None = None
        for marker in markers:
            if isinstance(marker, FSM):
                fsm_spec = marker
            elif isinstance(marker, Entity):
                self.add_entity(marker)
            elif isinstance(marker, Component):
                self.add_component(marker)
            elif isinstance(marker, Crud):
                self.add_crud(marker)
            elif isinstance(marker, Action):
                self.add_action(marker)
            elif isinstance(marker, Link):
                self.add_link(marker)
            elif isinstance(marker, Capability):
                self.add_capability(marker)
            elif isinstance(marker, Transition):
                self.add_orphan_transition(marker)

        if not inspect.isclass(obj):
            return

        members = vars(obj)
        transition_functions: set[int] = set()
        if fsm_spec is not None:
            transitions: list[Transition] = []
            for attr_name in sorted(members):
                member = members[attr_name]
                member_markers = getattr(member, annotations.MARKER_ATTR, ())
                for marker in member_markers:
                    if isinstance(marker, Transition):
                        transitions.append(replace(marker, fsm=fsm_spec.name))
                        transition_functions.add(id(member))
            transitions.sort(
                key=lambda t: (t.src, t.event, t.dst, t.handler or "")
            )
            fsm_spec.transitions = transitions
            self.add_fsm(fsm_spec)

        for attr_name in sorted(members):
            member = members[attr_name]
            if id(member) in transition_functions:
                continue
            self.scan(member)

    def build(self) -> Registry:
        return self.registry


@runtime_checkable
class Collector(Protocol):
    """Minimal collector contract: produce a registry, however you like."""

    def collect(self) -> Registry:  # pragma: no cover - protocol
        ...


@dataclass(slots=True)
class PythonImportCollector:
    """Default collector: import modules, then scan their runtime markers."""

    modules: Sequence[str]

    def collect(self) -> Registry:
        builder = RegistryBuilder()
        for module_name in self.modules:
            module = importlib.import_module(module_name)
            builder.add_module(module_name)
            for attr_name in sorted(vars(module)):
                if attr_name.startswith("__"):
                    continue
                builder.scan(getattr(module, attr_name))
        return builder.build()


def collect_objects(objects: Iterable[Any]) -> Registry:
    """Scan arbitrary objects (useful for tests and custom collectors)."""

    builder = RegistryBuilder()
    for obj in objects:
        builder.scan(obj)
    return builder.build()
