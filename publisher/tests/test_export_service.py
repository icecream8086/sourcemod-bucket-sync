"""``ExportService`` use cases: §4.6 gate, conflicts, atomic write, reexport."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from bucket_publisher.application.export_service import (
    ExportPlan,
    ExportReport,
    ExportService,
)
from bucket_publisher.domain.errors import ConflictError, StorageError
from bucket_publisher.domain.models import (
    DriftState,
    EntryStatus,
    ObjectRecord,
    ObjectState,
)
from fakes import (
    FakeClock,
    FakeConfigStore,
    FakeEventBus,
    FakeSyncMapGateway,
    InMemoryCatalog,
)

NOW = datetime(2026, 3, 4, 5, 6, 7, 8000, tzinfo=timezone.utc)
SHA_A = "a" * 64
SHA_B = "b" * 64
PATH = "out/sync_map.toml"


@pytest.fixture()
def env() -> SimpleNamespace:
    clock = FakeClock(NOW)
    catalog = InMemoryCatalog(now=clock.now)
    bus = FakeEventBus()
    config = FakeConfigStore()
    gateway = FakeSyncMapGateway()
    existing: set[str] = set()
    service = ExportService(
        catalog,
        config,
        bus,
        clock,
        gateway,
        path_exists=lambda path: path in existing,
    )
    profile = catalog.add_profile()
    return SimpleNamespace(
        clock=clock,
        catalog=catalog,
        bus=bus,
        config=config,
        gateway=gateway,
        existing=existing,
        service=service,
        profile=profile,
        pid=int(profile.id),
    )


def add(env: SimpleNamespace, key: str, **overrides) -> object:
    """Insert one entry directly (bypasses EntryService on purpose)."""
    local_path = overrides.pop("local_path", None)
    if local_path is not None:
        env.existing.add(local_path)
    return env.catalog.add_entry(env.pid, key, local_path=local_path, **overrides)


def codes(issues) -> list[str]:
    return [issue.code for issue in issues]


# --------------------------------------------------------------------------- #
# §4.6 gate
# --------------------------------------------------------------------------- #
def test_export_gate_includes_only_uploaded_enabled_and_disabled(
    env: SimpleNamespace,
) -> None:
    uploaded = add(
        env,
        "maps/up.vpk",
        status=EntryStatus.UPLOADED,
        sha256=SHA_A,
        local_path="/src/up.vpk",
    )
    draft = add(env, "maps/draft.vpk", sha256=SHA_B)
    failed = add(
        env, "maps/failed.vpk", status=EntryStatus.FAILED, sha256=SHA_B
    )
    disabled = add(
        env,
        "maps/disabled.vpk",
        sync=False,
        status=EntryStatus.DISABLED,
        sha256=SHA_B,
    )

    report = env.service.export(env.pid, PATH)

    assert isinstance(report, ExportReport)
    assert report.entries == 2
    text = env.gateway.last_text()
    assert "maps/up.vpk" in text
    assert "maps/disabled.vpk" in text
    assert "maps/draft.vpk" not in text
    assert "maps/failed.vpk" not in text
    assert "sync = false" in text
    # Omitted dest = the default formula is written as an omission (§5.1).
    assert 'dest = "left4dead2/addons/up.vpk"' not in text

    warnings = [
        issue for issue in report.issues if issue.code == "EXPORT_NEVER_UPLOADED"
    ]
    assert [issue.params["key"] for issue in warnings] == ["maps/disabled.vpk"]
    assert warnings[0].severity.value == "warning"

    data = env.gateway.files[PATH]
    assert report.sha256 == hashlib.sha256(data).hexdigest()
    assert report.size == len(data)
    assert env.config.export_results[-1][:2] == (PATH, report.sha256)
    assert env.config.config.export.last_sha256 == report.sha256
    # Exported rows no longer need a re-export; excluded drafts still do.
    assert env.catalog.entries[int(uploaded.id)].needs_reexport is False
    assert env.catalog.entries[int(draft.id)].needs_reexport is True
    assert env.catalog.entries[int(failed.id)].needs_reexport is True
    # ``mark_reexported`` is an optimistic write: the revision bumps.
    assert env.catalog.entries[int(uploaded.id)].revision == int(uploaded.revision) + 1


def test_never_uploaded_warning_is_suppressed_by_objects_evidence(
    env: SimpleNamespace,
) -> None:
    disabled = add(
        env,
        "maps/known.vpk",
        sync=False,
        status=EntryStatus.DISABLED,
        sha256=SHA_A,
        size=1024,
    )
    env.catalog.write(
        lambda session: session.objects.insert(
            ObjectRecord(
                profile_id=env.pid,
                key=disabled.key,
                size=1024,
                checksum_sha256=SHA_A,
                state=ObjectState.UPLOADED,
                drift=DriftState.CLEAN,
            ),
            now=NOW,
        )
    )

    report = env.service.export(env.pid, PATH)

    assert "EXPORT_NEVER_UPLOADED" not in codes(report.issues)


def test_export_sorted_by_effective_dest_then_key(env: SimpleNamespace) -> None:
    add(env, "maps/a.vpk", status=EntryStatus.UPLOADED, local_path="/src/a.vpk")
    add(
        env,
        "maps/z.vpk",
        status=EntryStatus.UPLOADED,
        dest="left4dead2/addons/z.vpk",
        local_path="/src/z.vpk",
    )
    add(
        env,
        "maps/b.vpk",
        status=EntryStatus.UPLOADED,
        dest="left4dead2/aaa.vpk",
        local_path="/src/b.vpk",
    )

    env.service.export(env.pid, PATH)

    text = env.gateway.last_text()
    order = [text.index(key) for key in ("maps/b.vpk", "maps/a.vpk", "maps/z.vpk")]
    assert order == sorted(order)


def test_export_is_byte_identical_across_runs(env: SimpleNamespace) -> None:
    add(
        env,
        "maps/up.vpk",
        status=EntryStatus.UPLOADED,
        sha256=SHA_A,
        local_path="/src/up.vpk",
    )

    first = env.service.export(env.pid, PATH)
    first_bytes = env.gateway.files[PATH]
    second = env.service.export(env.pid, PATH)

    assert env.gateway.files[PATH] == first_bytes
    assert second.sha256 == first.sha256
    assert first_bytes.decode("utf-8").startswith("# sync_map.toml")


# --------------------------------------------------------------------------- #
# blocking errors
# --------------------------------------------------------------------------- #
def test_duplicate_dest_conflict_blocks_export(env: SimpleNamespace) -> None:
    first = add(
        env,
        "maps/a.vpk",
        status=EntryStatus.UPLOADED,
        local_path="/src/a.vpk",
    )
    second = add(
        env,
        "maps/b.vpk",
        status=EntryStatus.UPLOADED,
        dest="left4dead2/addons/a.vpk",
        local_path="/src/b.vpk",
    )

    with pytest.raises(ConflictError) as caught:
        env.service.export(env.pid, PATH)

    error = caught.value
    assert error.code == "DEST_CONFLICT_DUPLICATE"
    assert set(error.entry_ids) >= {int(first.id), int(second.id)}
    assert "DEST_CONFLICT_DUPLICATE" in codes(error.issues)  # type: ignore[attr-defined]
    assert env.gateway.writes == []
    assert env.catalog.entries[int(first.id)].needs_reexport is True
    assert env.catalog.entries[int(second.id)].needs_reexport is True
    assert env.config.export_results == []


def test_conflict_with_an_enabled_draft_still_blocks(
    env: SimpleNamespace,
) -> None:
    uploaded = add(
        env,
        "maps/up.vpk",
        status=EntryStatus.UPLOADED,
        local_path="/src/up.vpk",
    )
    draft = add(env, "maps/draft.vpk", dest="left4dead2/addons/up.vpk")

    with pytest.raises(ConflictError) as caught:
        env.service.export(env.pid, PATH)

    assert caught.value.code == "DEST_CONFLICT_DUPLICATE"
    assert {int(uploaded.id), int(draft.id)} <= set(caught.value.entry_ids)
    assert env.gateway.writes == []


def test_missing_local_file_blocks_only_enabled_entries(
    env: SimpleNamespace,
) -> None:
    # Insert directly so /src/missing.vpk is *not* in the existing-path set.
    broken = env.catalog.add_entry(
        env.pid,
        "maps/broken.vpk",
        status=EntryStatus.UPLOADED,
        local_path="/src/missing.vpk",
    )
    with pytest.raises(ConflictError) as caught:
        env.service.export(env.pid, PATH)

    assert caught.value.code == "ENTRY_LOCAL_FILE_MISSING"
    assert int(broken.id) in caught.value.entry_ids
    assert env.gateway.writes == []


def test_missing_local_file_does_not_block_disabled_entries(
    env: SimpleNamespace,
) -> None:
    add(env, "maps/up.vpk", status=EntryStatus.UPLOADED, local_path="/src/up.vpk")
    disabled = add(
        env,
        "maps/off.vpk",
        sync=False,
        status=EntryStatus.DISABLED,
        local_path="/src/gone.vpk",
    )

    report = env.service.export(env.pid, PATH)

    assert report.entries == 2
    assert "maps/off.vpk" in env.gateway.last_text()
    assert int(disabled.id) not in report.stale_entry_ids


def test_export_empty_blocks_and_writes_nothing(env: SimpleNamespace) -> None:
    add(env, "maps/draft.vpk")

    with pytest.raises(ConflictError) as caught:
        env.service.export(env.pid, PATH)

    assert caught.value.code == "EXPORT_EMPTY"
    assert env.gateway.writes == []
    assert env.gateway.files == {}


# --------------------------------------------------------------------------- #
# atomic write / needs_reexport
# --------------------------------------------------------------------------- #
def test_atomic_failure_keeps_old_bytes_and_needs_reexport(
    env: SimpleNamespace,
) -> None:
    entry = add(
        env,
        "maps/up.vpk",
        status=EntryStatus.UPLOADED,
        sha256=SHA_A,
        local_path="/src/up.vpk",
    )
    env.gateway.files[PATH] = b"previous-canonical-bytes"
    env.gateway.fail_writes = True

    with pytest.raises(StorageError) as caught:
        env.service.export(env.pid, PATH)

    assert caught.value.code == "EXPORT_ATOMIC_REPLACE_FAILED"
    assert env.gateway.files[PATH] == b"previous-canonical-bytes"
    assert env.catalog.entries[int(entry.id)].needs_reexport is True
    assert env.config.export_results == []


def test_export_marks_reexported_only_for_unchanged_revisions(
    env: SimpleNamespace,
) -> None:
    entry = add(
        env,
        "maps/up.vpk",
        status=EntryStatus.UPLOADED,
        sha256=SHA_A,
        local_path="/src/up.vpk",
    )
    original_write = env.gateway.write_atomic

    def racing_write(path: str, data: bytes) -> None:
        original_write(path, data)
        current = env.catalog.entries[int(entry.id)]
        env.catalog.write(
            lambda session: session.entries.update(
                replace(current, dest="left4dead2/raced.vpk"), now=NOW
            )
        )

    env.gateway.write_atomic = racing_write

    report = env.service.export(env.pid, PATH)

    assert report.stale_entry_ids == (int(entry.id),)
    assert env.catalog.entries[int(entry.id)].needs_reexport is True
    assert env.config.export_results  # export itself still succeeded


def test_excluded_entries_keep_needs_reexport(env: SimpleNamespace) -> None:
    add(env, "maps/up.vpk", status=EntryStatus.UPLOADED, local_path="/src/up.vpk")
    draft = add(env, "maps/draft.vpk")

    env.service.export(env.pid, PATH)

    assert env.catalog.entries[int(draft.id)].needs_reexport is True


# --------------------------------------------------------------------------- #
# plan / preview
# --------------------------------------------------------------------------- #
def test_plan_export_is_side_effect_free(env: SimpleNamespace) -> None:
    add(env, "maps/up.vpk", status=EntryStatus.UPLOADED, local_path="/src/up.vpk")
    draft = add(env, "maps/draft.vpk")
    writes_before = env.catalog.writes

    plan = env.service.plan_export(env.pid)

    assert isinstance(plan, ExportPlan)
    assert plan.profile_id == env.pid
    assert plan.blocking is False
    assert plan.excluded == 1
    assert [row.key for row in plan.entries] == ["maps/up.vpk"]
    assert env.gateway.writes == []
    assert env.catalog.writes == writes_before
    assert env.catalog.entries[int(draft.id)].needs_reexport is True


def test_plan_reports_blocking_error_codes(env: SimpleNamespace) -> None:
    add(env, "maps/a.vpk", status=EntryStatus.UPLOADED, local_path="/src/a.vpk")
    add(
        env,
        "maps/b.vpk",
        status=EntryStatus.UPLOADED,
        dest="left4dead2/addons/a.vpk",
        local_path="/src/b.vpk",
    )

    plan = env.service.plan_export(env.pid)

    assert plan.blocking is True
    assert "DEST_CONFLICT_DUPLICATE" in codes(plan.errors)
    assert plan.blocking_entry_ids
