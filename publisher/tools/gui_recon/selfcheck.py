"""Dogfood: describe gui-recon with gui-recon annotations.

This module is checked by the tool itself::

    python -m gui_recon check --module gui_recon.selfcheck

It intentionally declares **no entity and no CRUD**: the tool has no data
entity whose create/read/update/delete surface would be meaningful, and faking
one just to make the CRUD check green would defeat the purpose.  What is
covered here is the rest of the tool: components, actions, FSM reachability,
cross-FSM links, naming, and capabilities.

The ``@action`` marks are attached to the *real* functions and methods of the
tool (not to empty stubs), so the declarations stay honest if a function is
renamed: the import in this module breaks.
"""

from __future__ import annotations

from . import action, capability, component, fsm, link, transition
from .checks.crud import check_crud
from .checks.fsm import check_fsm, link_reachable
from .cli import main as cli_main
from .collector import PythonImportCollector, RegistryBuilder
from .report import Report


# -- components -------------------------------------------------------------
# Modules cannot carry attributes reliably through scanning, so each one is
# represented by a small marker class; the real code is annotated below.
@component("collector", kind="service", title="Annotation collectors")
class CollectorComponent:
    """``gui_recon.collector``: import/AST/TOML backends produce a Registry."""


@component("checks.fsm", kind="service", title="FSM and link checks")
class FsmChecksComponent:
    """``gui_recon.checks.fsm``: Z3 reachability and product automata."""


@component("checks.crud", kind="service", title="CRUD coverage checks")
class CrudChecksComponent:
    """``gui_recon.checks.crud``: C/R/U/D set coverage."""


@component("report", kind="service", title="Issue report renderers")
class ReportComponent:
    """``gui_recon.report``: stable JSON and grouped text."""


@component("cli", kind="service", title="Command line entry point")
class CliComponent:
    """``gui_recon.cli``: config loading, overrides, exit codes."""


# -- actions on the real callables -----------------------------------------
action("collector.collect", component="collector")(PythonImportCollector.collect)
action("collector.scan", component="collector")(RegistryBuilder.scan)
action("checks.fsm.check", component="checks.fsm")(check_fsm)
action("checks.fsm.link", component="checks.fsm")(link_reachable)
action("checks.crud.check", component="checks.crud")(check_crud)
action("report.json", component="report")(Report.to_dict)
action("report.text", component="report")(Report.render_text)
action("cli.main", component="cli")(cli_main)


# -- first FSM: one reconciliation run --------------------------------------
@fsm(
    "recon_run",
    initial="idle",
    states=["idle", "loaded", "checked", "reported", "failed"],
    terminal=["reported", "failed"],
    description="One gui-recon run: load annotations, check, report",
)
class ReconRunFsm:
    @transition("load", src="idle", dst="loaded", action="collector.collect")
    def load(self) -> None:
        ...

    @transition("checked", src="loaded", dst="checked", action="checks.fsm.check")
    def checked(self) -> None:
        ...

    @transition("reported", src="checked", dst="reported", action="report.json")
    def reported(self) -> None:
        ...

    @transition("fail", src="loaded", dst="failed")
    def fail_after_load(self) -> None:
        ...

    @transition("fail", src="checked", dst="failed")
    def fail_after_check(self) -> None:
        ...


# -- second FSM: rendering the report --------------------------------------
@fsm(
    "reporting",
    initial="ready",
    states=["ready", "written", "failed"],
    terminal=["written", "failed"],
    description="Render the collected registry to text or JSON",
)
class ReportingFsm:
    @transition("write", src="ready", dst="written", action="report.text")
    def write(self) -> None:
        ...

    @transition("fail", src="ready", dst="failed")
    def fail(self) -> None:
        ...


@link(
    src="recon_run.checked",
    dst="reporting.write",
    description="A finished check enables writing the report",
)
def checked_enables_report() -> None:
    ...


# -- capabilities (disjoint on purpose) ------------------------------------
@capability("fsm-reachability", provides=["FSM:reachability"])
def fsm_reachability_capability() -> None:
    ...


@capability("fsm-link", provides=["FSM:link"])
def fsm_link_capability() -> None:
    ...


@capability("crud-coverage", provides=["CRUD:coverage"])
def crud_coverage_capability() -> None:
    ...
