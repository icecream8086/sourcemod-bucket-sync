"""gui-recon public API.

Annotations are the specification, Z3 is the prover, the report is the
reconciliation sheet.  Import this module from any project (GUI, service, or
plain library) and annotate where the functionality is declared.
"""

from __future__ import annotations

from .annotations import (
    action,
    capability,
    component,
    crud,
    entity,
    fsm,
    link,
    screen,
    transition,
)
from .collector import (
    Collector,
    PythonImportCollector,
    Registry,
    RegistryBuilder,
    collect_objects,
)
from .model import (
    Action,
    Capability,
    Component,
    Crud,
    Entity,
    FSM,
    Link,
    Screen,
    Transition,
)
from .report import SCHEMA_VERSION, Issue, Report, Severity
from .report import __version__

__all__ = [
    "Action",
    "Capability",
    "Collector",
    "Component",
    "Crud",
    "Entity",
    "FSM",
    "Issue",
    "Link",
    "PythonImportCollector",
    "Registry",
    "RegistryBuilder",
    "SCHEMA_VERSION",
    "Screen",
    "Severity",
    "Transition",
    "__version__",
    "action",
    "capability",
    "collect_objects",
    "component",
    "crud",
    "entity",
    "fsm",
    "link",
    "screen",
    "transition",
]
