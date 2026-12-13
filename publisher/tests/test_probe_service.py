"""ConnectionProbeService + ConnectivityState: cache, persistence, failures."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from bucket_publisher.application.connectivity import ConnectivityState
from bucket_publisher.application.probe_service import ConnectionProbeService
from bucket_publisher.domain.models import (
    BucketProfile,
    DegradedCode,
    ProfileCapability,
)
from bucket_publisher.ports.object_storage import (
    AuthError,
    BucketNotFound,
    StorageCapabilities,
    StorageUnavailable,
)
from bucket_publisher.ports.settings import ProbeSettings
from fakes_upload import FakeCatalog, FakeClock, FakeConfigStore, FakeObjectStorage

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


class _Log:
    def __init__(self) -> None:
        self.warnings: list[tuple[str, tuple[object, ...]]] = []

    def warning(self, message: str, *args: object) -> None:
        self.warnings.append((message, args))


def _profile(**overrides) -> BucketProfile:
    values = dict(
        name="p",
        endpoint="https://user:pass@s3.example.test:9000/prefix",
        region="us-east-1",
        bucket="bucket",
        path_style=True,
        id=1,
    )
    values.update(overrides)
    return BucketProfile(**values)


def _setup(*, probe: ProbeSettings | None = None, capabilities=None):
    catalog = FakeCatalog()
    storage = FakeObjectStorage()
    if capabilities is not None:
        storage.probe_capabilities = capabilities
    clock = FakeClock(start=NOW)
    config = FakeConfigStore(probe=probe or ProbeSettings())
    log = _Log()
    service = ConnectionProbeService(
        storage_factory=lambda profile: storage,
        catalog=catalog,
        clock=clock,
        config=config,
        log=log,
    )
    return service, storage, catalog, clock, log


def _caps(**overrides) -> StorageCapabilities:
    values = dict(
        s3_standard=True,
        sha256_single_put=True,
        sha256_multipart_part=True,
        multipart=True,
        degraded=(),
        probe_version=1,
        probed_at=NOW,
    )
    values.update(overrides)
    return StorageCapabilities(**values)


def test_probe_persists_one_row_with_degraded_child_codes():
    caps = _caps(degraded=(DegradedCode.PROBE_LIST_PARTS_MISSING,))
    service, storage, catalog, _clock, _log = _setup(capabilities=caps)
    result = service.probe(_profile())
    assert result.s3_standard is True
    row = catalog.capability(1)
    assert row is not None
    assert row.profile_id == 1
    assert row.multipart is True
    assert row.probe_version == 1
    assert row.degraded_codes == (DegradedCode.PROBE_LIST_PARTS_MISSING.value,)
    assert row.probed_at == NOW
    assert storage.probe_calls == 1


def test_fresh_cache_is_reused_without_network():
    service, storage, _catalog, _clock, _log = _setup()
    assert service.probe(_profile()) is not None
    assert storage.probe_calls == 1
    second = service.probe(_profile())
    assert storage.probe_calls == 1
    assert second is not None and second.s3_standard is True


def test_stale_cache_is_reprobed():
    service, storage, _catalog, clock, _log = _setup()
    service.probe(_profile())
    clock.advance(ProbeSettings().cache_success + 1)
    service.probe(_profile())
    assert storage.probe_calls == 2


def test_force_reprobes_even_when_fresh():
    service, storage, _catalog, _clock, _log = _setup()
    service.probe(_profile())
    service.probe(_profile(), force=True)
    assert storage.probe_calls == 2


def test_network_failure_returns_assumed_capabilities_and_writes_nothing():
    service, storage, catalog, _clock, log = _setup()
    storage.probe_error = StorageUnavailable("offline")
    result = service.probe(_profile())
    assert result.s3_standard is True
    assert result.multipart is True
    assert result.degraded == (DegradedCode.PROBE_UNAVAILABLE,)
    assert result.probed_at is None
    assert service.usable(result) is True
    assert catalog.capability(1) is None
    assert log.warnings
    message, args = log.warnings[0]
    assert "probe failed" in message
    assert args[1] == "s3.example.test:9000"
    assert "user" not in str(args)
    assert "pass" not in str(args)


def test_failure_cache_avoids_hammering_the_backend():
    service, storage, _catalog, clock, _log = _setup()
    storage.probe_error = StorageUnavailable("offline")
    service.probe(_profile())
    storage.probe_error = None
    clock.advance(60)
    result = service.probe(_profile())
    assert storage.probe_calls == 1
    assert result.degraded == (DegradedCode.PROBE_UNAVAILABLE,)
    clock.advance(ProbeSettings().cache_failure + 1)
    service.probe(_profile())
    assert storage.probe_calls == 2


def test_not_s3_standard_is_persisted_and_not_usable():
    caps = _caps(
        s3_standard=False,
        multipart=False,
        sha256_multipart_part=False,
        degraded=(DegradedCode.PROBE_PARTIAL,),
    )
    service, _storage, catalog, _clock, _log = _setup(capabilities=caps)
    result = service.probe(_profile())
    row = catalog.capability(1)
    assert row is not None and row.s3_standard is False
    assert service.usable(result) is False


def test_auth_and_bucket_errors_propagate_without_persisting():
    for error in (AuthError("bad key"), BucketNotFound("no bucket")):
        service, storage, catalog, _clock, _log = _setup()
        storage.probe_error = error
        with pytest.raises(type(error)):
            service.probe(_profile())
        assert catalog.capability(1) is None


def test_tier_two_uses_adapter_probe_tier():
    service, storage, _catalog, _clock, _log = _setup()
    service.probe(_profile(), tier=2, force=True)
    assert storage.probe_tier_calls == [2]


def test_template_replaces_stale_degraded_codes():
    service, storage, catalog, _clock, _log = _setup()
    storage.probe_capabilities = _caps(
        degraded=(DegradedCode.CHECKSUM_MULTIPART_UNSUPPORTED,)
    )
    service.probe(_profile(), force=True)
    first = catalog.capability(1)
    assert first.degraded_codes == (DegradedCode.CHECKSUM_MULTIPART_UNSUPPORTED.value,)
    storage.probe_capabilities = _caps(degraded=())
    service.probe(_profile(), force=True)
    second = catalog.capability(1)
    assert second.degraded_codes == ()
    assert second.revision > first.revision


def test_cached_projects_row_and_is_fresh():
    service, storage, _catalog, clock, _log = _setup()
    assert service.cached(1) is None
    assert service.is_fresh(None) is False
    service.probe(_profile())
    cached = service.cached(1)
    assert cached is not None and cached.probed_at == NOW
    assert cached.degraded == ()
    assert service.is_fresh(cached) is True
    clock.advance(ProbeSettings().cache_success + 1)
    assert service.is_fresh(cached) is False


def test_unknown_degraded_code_is_projected_as_partial():
    service, _storage, catalog, _clock, _log = _setup()
    catalog.write(
        lambda session: session.capabilities.replace(
            ProfileCapability(
                profile_id=1,
                probed_at=NOW,
                s3_standard=True,
                sha256_single_put=True,
                sha256_multipart_part=True,
                multipart=True,
                probe_version=1,
                degraded_codes=("SOME_FUTURE_CODE",),
            ),
            expected_revision=None,
        )
    )
    cached = service.cached(1)
    assert cached is not None
    assert cached.degraded == (DegradedCode.PROBE_PARTIAL,)


# ---------------------------------------------------------------------------
# ConnectivityState
# ---------------------------------------------------------------------------


def test_connectivity_projection_tracks_probe_and_transfer_outcomes():
    state = ConnectivityState()
    state.apply_capabilities(_caps(degraded=(DegradedCode.PROBE_LIST_PARTS_MISSING,)))
    assert state.is_online
    assert state.degraded == (DegradedCode.PROBE_LIST_PARTS_MISSING.value,)
    assert state.last_error_code is None

    state.note_probe_failure("UPLOAD_NETWORK")
    assert not state.is_online
    assert state.last_error_code == "UPLOAD_NETWORK"

    state.note_transfer_success(at=NOW)
    assert state.is_online
    assert state.last_error_code is None

    state.note_transfer_failure("UPLOAD_RATE_LIMITED")
    snapshot = state.snapshot()
    assert snapshot["online"] is False
    assert snapshot["last_error_code"] == "UPLOAD_RATE_LIMITED"
