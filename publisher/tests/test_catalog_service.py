"""``CatalogService`` use cases: profile identity, active profile, stats.

All tests run against :class:`fakes.InMemoryCatalog`, which implements
``ports/catalog.CatalogStore`` with the same natural-key, cascade and
timing semantics as the SQLite adapter, so the service is exercised through the
real transaction boundary.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from dataclasses import replace
from types import SimpleNamespace

import pytest

from bucket_publisher.application.catalog_service import (
    PROFILE_BUCKET_INVALID,
    PROFILE_ENDPOINT_INVALID,
    PROFILE_IDENTITY_CONFLICT,
    PROFILE_NAME_INVALID,
    PROFILE_REGION_INVALID,
    STORE_NOT_FOUND,
    CatalogService,
    ObjectSummary,
)
from bucket_publisher.domain.errors import (
    ConflictError,
    RevisionConflict,
    StorageError,
    ValidationFailure,
)
from bucket_publisher.domain.events import ProfileChanged
from bucket_publisher.domain.models import (
    DegradedCode,
    DriftState,
    EntryStatus,
    ObjectRecord,
    ObjectState,
    ProfileCapability,
    UploadSession,
)
from fakes import FakeClock, FakeConfigStore, FakeEventBus, InMemoryCatalog

NOW = datetime(2026, 3, 4, 5, 6, 7, 8000, tzinfo=timezone.utc)
SHA = "a" * 64
IDENTITY = {
    "endpoint": "http://127.0.0.1:9000",
    "bucket": "bucket-a",
    "region": "us-east-1",
}


@pytest.fixture()
def env() -> SimpleNamespace:
    clock = FakeClock(NOW)
    catalog = InMemoryCatalog(now=clock.now)
    bus = FakeEventBus()
    config = FakeConfigStore()
    service = CatalogService(catalog, config, bus, clock)
    return SimpleNamespace(
        clock=clock, catalog=catalog, bus=bus, config=config, service=service
    )


# --------------------------------------------------------------------------- #
# create / list
# --------------------------------------------------------------------------- #
def test_create_profile_assigns_id_and_stamps_clock(env: SimpleNamespace) -> None:
    profile = env.service.create_profile("main", **IDENTITY)

    assert profile.id == 1
    assert profile.name == "main"
    assert profile.endpoint == IDENTITY["endpoint"]
    assert profile.bucket == IDENTITY["bucket"]
    assert profile.region == IDENTITY["region"]
    assert profile.path_style is True
    assert profile.created_at == NOW
    assert profile.updated_at == NOW
    assert env.service.list_profiles() == (profile,)
    assert env.service.get_profile(profile.id) == profile
    assert env.service.get_profile(404) is None


def test_create_profile_trims_display_name(env: SimpleNamespace) -> None:
    profile = env.service.create_profile("  main  ", **IDENTITY)
    assert profile.name == "main"


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("name", "", PROFILE_NAME_INVALID),
        ("name", "x" * 65, PROFILE_NAME_INVALID),
        ("name", "bad\nname", PROFILE_NAME_INVALID),
        ("endpoint", "ftp://example.com", PROFILE_ENDPOINT_INVALID),
        ("endpoint", "https://example.com/", PROFILE_ENDPOINT_INVALID),
        ("endpoint", "https://user:pw@example.com", PROFILE_ENDPOINT_INVALID),
        ("endpoint", "https://example.com?x=1", PROFILE_ENDPOINT_INVALID),
        ("endpoint", "example.com", PROFILE_ENDPOINT_INVALID),
        ("bucket", "", PROFILE_BUCKET_INVALID),
        ("bucket", "a/b", PROFILE_BUCKET_INVALID),
        ("bucket", "s3://bucket", PROFILE_BUCKET_INVALID),
        ("region", "", PROFILE_REGION_INVALID),
        ("region", "  ", PROFILE_REGION_INVALID),
    ],
)
def test_create_profile_rejects_invalid_identity(
    env: SimpleNamespace, field: str, value: str, code: str
) -> None:
    kwargs = dict(IDENTITY)
    name = "main"
    if field == "name":
        name = value
    else:
        kwargs[field] = value

    with pytest.raises(ValidationFailure) as caught:
        env.service.create_profile(name, **kwargs)

    assert code in {issue.code for issue in caught.value.issues}
    assert caught.value.issues[0].field == field
    assert env.catalog.writes == 0
    assert env.service.list_profiles() == ()


def test_duplicate_natural_key_is_conflict_and_rolls_back(
    env: SimpleNamespace,
) -> None:
    first = env.service.create_profile("main", **IDENTITY)

    with pytest.raises(ConflictError) as caught:
        env.service.create_profile("another display name", **IDENTITY)

    assert caught.value.code == PROFILE_IDENTITY_CONFLICT
    assert caught.value.entry_ids == (first.id,)
    assert env.service.list_profiles() == (first,)


def test_duplicate_name_with_different_bucket_is_allowed(
    env: SimpleNamespace,
) -> None:
    first = env.service.create_profile("main", **IDENTITY)
    second = env.service.create_profile(
        "main", **{**IDENTITY, "bucket": "bucket-b"}
    )
    assert first.id != second.id
    assert len(env.service.list_profiles()) == 2


# --------------------------------------------------------------------------- #
# update / delete
# --------------------------------------------------------------------------- #
def test_update_profile_keeps_created_at_and_bumps_updated_at(
    env: SimpleNamespace,
) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    env.clock.advance(60)

    renamed = env.service.update_profile(profile.id, name="renamed")

    assert renamed.id == profile.id
    assert renamed.name == "renamed"
    assert renamed.created_at == profile.created_at
    assert renamed.updated_at > profile.updated_at
    assert env.service.get_profile(profile.id) == renamed


def test_update_profile_bumps_revision_and_stale_write_conflicts(
    env: SimpleNamespace,
) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    assert profile.revision == 1

    renamed = env.service.update_profile(profile.id, name="renamed")

    assert renamed.revision == 2
    # A write based on the revision read before the update is refused.
    with pytest.raises(RevisionConflict):
        env.catalog.write(
            lambda session: session.profiles.update(
                replace(profile, name="stale"), now=NOW
            )
        )
    assert env.service.get_profile(profile.id) == renamed


def test_update_profile_onto_occupied_identity_conflicts(
    env: SimpleNamespace,
) -> None:
    first = env.service.create_profile("main", **IDENTITY)
    env.service.create_profile("other", **{**IDENTITY, "bucket": "bucket-b"})

    with pytest.raises(ConflictError) as caught:
        env.service.update_profile(first.id, bucket="bucket-b")

    assert caught.value.code == PROFILE_IDENTITY_CONFLICT
    assert env.service.get_profile(first.id).bucket == "bucket-a"


def test_update_profile_missing_raises_store_not_found(
    env: SimpleNamespace,
) -> None:
    with pytest.raises(StorageError) as caught:
        env.service.update_profile(999, name="x")
    assert caught.value.code == STORE_NOT_FOUND


def test_update_profile_identity_change_publishes_profile_changed_after_write(
    env: SimpleNamespace,
) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    observed: list[str] = []
    original_publish = env.bus.publish

    def publish(event: object) -> None:
        # The catalog row must already carry the new endpoint at event time.
        assert env.service.get_profile(profile.id).endpoint == "https://s3.example.com"
        observed.append(type(event).__name__)
        original_publish(event)

    env.bus.publish = publish
    env.service.update_profile(profile.id, endpoint="https://s3.example.com")

    assert observed == ["ProfileChanged"]


def test_update_profile_name_only_does_not_publish(
    env: SimpleNamespace,
) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    env.bus.clear()

    env.service.update_profile(profile.id, name="renamed")

    assert env.bus.of_type(ProfileChanged) == []


def test_delete_profile_cascades_and_clears_active_pointer(
    env: SimpleNamespace,
) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    env.service.set_active_profile(profile.id)
    env.bus.clear()
    pid = int(profile.id)
    entry = env.catalog.add_entry(pid, "maps/a.vpk", sha256=SHA)
    env.catalog.write(
        lambda session: session.objects.insert(
            ObjectRecord(
                profile_id=pid,
                key="maps/a.vpk",
                size=10,
                checksum_sha256=SHA,
                state=ObjectState.UPLOADED,
                drift=DriftState.CLEAN,
            ),
            now=NOW,
        )
    )
    env.catalog.write(
        lambda session: session.uploads.insert(
            UploadSession(
                profile_id=pid,
                key=entry.key,
                size=10,
                sha256=SHA,
                upload_id="upload-1",
            ),
            now=NOW,
        )
    )

    env.service.delete_profile(profile.id)

    assert env.catalog.profiles.get(pid) is None
    assert env.catalog.entry_rows(pid) == []
    assert env.catalog.objects == {}
    assert env.catalog.sessions == {}
    assert env.config.active_profile_calls == [pid, None]
    events = env.bus.of_type(ProfileChanged)
    assert events and events[-1].profile_id is None


def test_delete_inactive_profile_keeps_active_and_publishes_nothing(
    env: SimpleNamespace,
) -> None:
    main = env.service.create_profile("main", **IDENTITY)
    spare = env.service.create_profile("spare", **{**IDENTITY, "bucket": "bucket-b"})
    env.service.set_active_profile(main.id)
    env.bus.clear()

    env.service.delete_profile(spare.id)

    assert env.service.active_profile_id() == main.id
    assert env.bus.events == []


# --------------------------------------------------------------------------- #
# active profile
# --------------------------------------------------------------------------- #
def test_set_active_profile_writes_config_then_publishes(
    env: SimpleNamespace,
) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    order: list[str] = []
    original_set = env.config.set_active_profile
    original_publish = env.bus.publish

    def tracked_set(profile_id: int | None) -> None:
        order.append("config")
        original_set(profile_id)

    def tracked_publish(event: object) -> None:
        assert isinstance(event, ProfileChanged)
        order.append("event")
        original_publish(event)

    env.config.set_active_profile = tracked_set
    env.bus.publish = tracked_publish

    env.service.set_active_profile(profile.id)

    assert order == ["config", "event"]
    assert env.config.active_profile_calls == [profile.id]
    assert env.service.active_profile_id() == profile.id
    assert env.service.active_profile() == profile


def test_set_active_profile_rejects_unknown_profile(
    env: SimpleNamespace,
) -> None:
    with pytest.raises(StorageError) as caught:
        env.service.set_active_profile(999)
    assert caught.value.code == STORE_NOT_FOUND
    assert env.config.active_profile_calls == []
    assert env.bus.events == []


def test_set_active_profile_none_and_dangling_pointer(
    env: SimpleNamespace,
) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    env.service.set_active_profile(profile.id)
    env.service.set_active_profile(None)
    assert env.service.active_profile() is None

    # A config that points at a deleted profile resolves to ``None`` instead of
    # guessing another row.
    env.config.set_active_profile(4242)
    assert env.service.active_profile_id() == 4242
    assert env.service.active_profile() is None


# --------------------------------------------------------------------------- #
# stats / delegate
# --------------------------------------------------------------------------- #
def test_stats_counts_by_status(env: SimpleNamespace) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    pid = int(profile.id)
    for index, status in enumerate(
        [
            EntryStatus.DRAFT,
            EntryStatus.DRAFT,
            EntryStatus.UPLOADED,
            EntryStatus.FAILED,
            EntryStatus.DISABLED,
        ]
    ):
        env.catalog.add_entry(pid, f"maps/{index}.vpk", status=status)

    stats = env.service.stats(pid)

    assert stats.profile_id == pid
    assert stats.draft == 2
    assert stats.uploaded == 1
    assert stats.failed == 1
    assert stats.disabled == 1
    assert stats.total == 5
    assert stats.count(EntryStatus.UPLOADED) == 1


def test_stats_of_empty_profile_is_zero_filled(env: SimpleNamespace) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    stats = env.service.stats(int(profile.id))
    assert stats.total == 0
    assert stats.draft == stats.uploaded == stats.failed == stats.disabled == 0


def test_list_entries_delegate_filters(env: SimpleNamespace) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    pid = int(profile.id)
    first = env.catalog.add_entry(pid, "maps/a.vpk", sync=True)
    second = env.catalog.add_entry(pid, "maps/b.vpk", sync=False)

    assert [row.id for row in env.service.list_entries(pid)] == [first.id, second.id]
    assert [
        row.id for row in env.service.list_entries(pid, sync=False)
    ] == [second.id]
    assert [
        row.id for row in env.service.list_entries(pid, search="b.vpk")
    ] == [second.id]


# --------------------------------------------------------------------------- #
# capability / object-cache readings (read-only, never a network probe)
# --------------------------------------------------------------------------- #
def test_capability_returns_the_persisted_probe_snapshot(
    env: SimpleNamespace,
) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    pid = int(profile.id)
    assert env.service.capability(pid) is None  # never probed

    snapshot = ProfileCapability(
        profile_id=pid,
        probed_at=NOW,
        s3_standard=True,
        sha256_single_put=True,
        sha256_multipart_part=False,
        multipart=True,
        probe_version=1,
        degraded_codes=(DegradedCode.CHECKSUM_MULTIPART_UNSUPPORTED.value,),
    )
    stored = env.catalog.write(
        lambda session: session.capabilities.replace(
            snapshot, expected_revision=None
        )
    )

    assert env.service.capability(pid) == stored
    assert env.service.capability(pid).degraded_codes == (
        DegradedCode.CHECKSUM_MULTIPART_UNSUPPORTED.value,
    )
    assert env.service.capability(999) is None


def test_object_summary_counts_rows_and_newest_last_seen(
    env: SimpleNamespace,
) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    pid = int(profile.id)
    other = env.service.create_profile("spare", **{**IDENTITY, "bucket": "bucket-b"})
    earlier = NOW - timedelta(hours=2)
    later = NOW - timedelta(minutes=5)
    for target, key, stamp in (
        (pid, "maps/a.vpk", earlier),
        (pid, "maps/b.vpk", later),
        (int(other.id), "maps/other.vpk", NOW),
    ):
        env.catalog.write(
            lambda session, target=target, key=key, stamp=stamp: session.objects.insert(
                ObjectRecord(profile_id=target, key=key, last_seen_at=stamp),
                now=NOW,
            )
        )

    summary = env.service.object_summary(pid)

    assert isinstance(summary, ObjectSummary)
    assert summary == ObjectSummary(profile_id=pid, count=2, last_seen_at=later)
    # The other profile's cache row never leaks into this summary.
    assert env.service.object_summary(int(other.id)).count == 1


def test_object_summary_of_an_empty_cache_is_zero_and_none(
    env: SimpleNamespace,
) -> None:
    profile = env.service.create_profile("main", **IDENTITY)

    summary = env.service.object_summary(int(profile.id))

    assert summary.count == 0
    assert summary.last_seen_at is None


def test_capability_and_object_summary_are_read_only(env: SimpleNamespace) -> None:
    profile = env.service.create_profile("main", **IDENTITY)
    pid = int(profile.id)
    writes_before = env.catalog.writes

    assert env.service.capability(pid) is None
    assert env.service.object_summary(pid).count == 0

    assert env.catalog.writes == writes_before
    assert env.catalog.reads >= 2

