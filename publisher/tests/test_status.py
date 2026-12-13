"""Tests for ``domain.status`` (DOMAIN-MODEL sections 3 and 5.5)."""

from __future__ import annotations

import pytest

from bucket_publisher.domain.models import EntryStatus, Severity
from bucket_publisher.domain.status import (
    NO_REEXPORT_EVENTS,
    PUBLISH_CANDIDATE_STATUSES,
    REEXPORT_EVENTS,
    TRANSITIONS,
    EntryEvent,
    Transition,
    apply,
    can_transition,
    is_publish_candidate,
    needs_reexport,
)

S = EntryStatus


def test_every_table_row_is_allowed_and_applies() -> None:
    for (current, event), targets in TRANSITIONS.items():
        assert can_transition(current, event) is True
        result = apply(current, event)
        assert isinstance(result, Transition)
        assert result.ok is True
        assert result.status in targets
        assert result.issue is None


def test_transition_table_covers_all_states_and_events() -> None:
    events = set(EntryEvent)
    for status in S:
        # Every state must be reachable/handled by at least one event.
        assert any(row[0] is status for row in TRANSITIONS), status
    for event in events:
        assert any(row[1] is event for row in TRANSITIONS), event


@pytest.mark.parametrize(
    ("current", "event"),
    [
        (S.UPLOADED, EntryEvent.UPLOAD_FAILED),
        (S.DISABLED, EntryEvent.UPLOAD_SUCCEEDED),
        (S.DISABLED, EntryEvent.UPLOAD_FAILED),
    ],
)
def test_illegal_transitions_do_not_raise(current: EntryStatus, event: EntryEvent) -> None:
    assert can_transition(current, event) is False
    result = apply(current, event)
    assert result.ok is False
    assert result.status is current
    assert result.needs_reexport is False
    assert result.issue is not None
    assert result.issue.code == "ENTRY_INVALID_TRANSITION"
    assert result.issue.severity is Severity.ERROR
    assert result.issue.params["from"] == current.value
    assert result.issue.params["event"] == event.value


def test_unknown_event_is_illegal_not_an_exception() -> None:
    assert can_transition(S.DRAFT, "teleported") is False
    result = apply(S.DRAFT, "teleported")
    assert result.ok is False
    assert result.issue is not None
    assert result.issue.params["event"] == "teleported"


def test_upload_success_draft_and_failed_become_uploaded() -> None:
    for current in (S.DRAFT, S.FAILED):
        result = apply(current, EntryEvent.UPLOAD_SUCCEEDED)
        assert (result.ok, result.status, result.needs_reexport) == (True, S.UPLOADED, True)


def test_upload_failure_moves_draft_to_failed() -> None:
    result = apply(S.DRAFT, EntryEvent.UPLOAD_FAILED)
    assert (result.status, result.needs_reexport) == (S.FAILED, True)


def test_idempotent_events_do_not_require_reexport() -> None:
    cases = [
        (S.UPLOADED, EntryEvent.UPLOAD_SUCCEEDED),
        (S.FAILED, EntryEvent.UPLOAD_FAILED),
        (S.DISABLED, EntryEvent.SYNC_DISABLED),
        (S.DRAFT, EntryEvent.SYNC_ENABLED),
        (S.UPLOADED, EntryEvent.SYNC_ENABLED),
        (S.FAILED, EntryEvent.SYNC_ENABLED),
    ]
    for current, event in cases:
        result = apply(current, event)
        assert result.ok is True
        assert result.status is current
        assert result.needs_reexport is False


def test_content_changed_falls_back_to_draft() -> None:
    for current in (S.UPLOADED, S.FAILED):
        result = apply(current, EntryEvent.CONTENT_CHANGED)
        assert result.status is S.DRAFT
        assert result.needs_reexport is True


def test_content_changed_on_disabled_keeps_disabled_but_reexports() -> None:
    result = apply(S.DISABLED, EntryEvent.CONTENT_CHANGED)
    assert result.status is S.DISABLED
    assert result.needs_reexport is True


def test_sync_disabled_from_every_status() -> None:
    for current in S:
        result = apply(current, EntryEvent.SYNC_DISABLED)
        assert result.ok is True
        assert result.status is S.DISABLED
        assert result.needs_reexport is (current is not S.DISABLED)


def test_sync_enabled_without_evidence_returns_to_draft() -> None:
    result = apply(S.DISABLED, EntryEvent.SYNC_ENABLED)
    assert result.status is S.DRAFT
    assert result.needs_reexport is True


def test_sync_enabled_with_evidence_returns_to_uploaded() -> None:
    result = apply(S.DISABLED, EntryEvent.SYNC_ENABLED, has_evidence=True)
    assert result.status is S.UPLOADED
    assert result.needs_reexport is True


def test_evidence_only_matters_for_disabled_sync_enabled() -> None:
    plain = apply(S.DRAFT, EntryEvent.UPLOAD_SUCCEEDED)
    with_evidence = apply(S.DRAFT, EntryEvent.UPLOAD_SUCCEEDED, has_evidence=True)
    assert plain.status is with_evidence.status is S.UPLOADED


def test_can_transition_accepts_string_event_values() -> None:
    assert can_transition(S.DRAFT, "upload_succeeded") is True
    assert can_transition(S.DRAFT, "nope") is False


def test_needs_reexport_events() -> None:
    assert REEXPORT_EVENTS == {event.value for event in EntryEvent}
    for event in EntryEvent:
        assert needs_reexport(event) is True
        assert needs_reexport(event.value) is True
    for event in NO_REEXPORT_EVENTS:
        assert needs_reexport(event) is False
    assert needs_reexport("unknown_event") is False


def test_publish_candidates() -> None:
    assert PUBLISH_CANDIDATE_STATUSES == (S.DRAFT, S.FAILED)
    assert is_publish_candidate(S.DRAFT) is True
    assert is_publish_candidate(S.FAILED) is True
    assert is_publish_candidate(S.UPLOADED) is False
    assert is_publish_candidate(S.DISABLED) is False
