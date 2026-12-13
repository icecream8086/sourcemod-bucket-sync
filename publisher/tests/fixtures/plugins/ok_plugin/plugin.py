import sys as _sys
_sys.__bsp_test_imports__ = list(getattr(_sys, "__bsp_test_imports__", [])) + ["com.example.ok"]

"""Fixture: the happy path — validator + ui_action + settings_section + lifecycle."""

from bucket_publisher.domain.models import Severity, ValidationIssue
from bucket_publisher.plugin_api import (
    SelectionSnapshot,
    SettingField,
    SettingsSectionDescriptor,
    UiActionDescriptor,
)


class OkValidator:
    validator_id = "ok-validator"

    def validate(self, entry, ctx):
        return (
            ValidationIssue(code="plugin.ok.fixture", severity=Severity.INFO, field="key"),
        )


class OkActions:
    def __init__(self) -> None:
        self.invocations = 0

    def action_descriptors(self):
        return (
            UiActionDescriptor(
                action_id="ok-action",
                title_key="action.title",
                menu="tools",
            ),
        )

    def invoke(self, action_id, host, selection: SelectionSnapshot):
        self.invocations += 1


class OkSettings:
    def settings_descriptor(self):
        return SettingsSectionDescriptor(
            section_id="ok-section",
            title_key="section.title",
            fields=(SettingField(name="label", type="str", default="default"),),
        )

    def on_settings_changed(self, changed):
        return None


class OkLifecycle:
    def __init__(self) -> None:
        self.calls = []

    def on_loaded(self):
        self.calls.append("loaded")

    def on_app_ready(self, host):
        self.calls.append(("app_ready", host.app_version))

    def on_shutdown(self, deadline_ms):
        self.calls.append(("shutdown", deadline_ms))


class Plugin:
    manifest = None

    def __init__(self) -> None:
        self.deactivated = []
        self.lifecycle = OkLifecycle()
        self.actions = OkActions()

    def activate(self, ctx) -> None:
        ctx.register_validator(OkValidator())
        ctx.register_ui_action(self.actions)
        ctx.register_settings_section(OkSettings())
        ctx.register_lifecycle(self.lifecycle)

    def deactivate(self, reason) -> None:
        self.deactivated.append(reason)


plugin = Plugin()
