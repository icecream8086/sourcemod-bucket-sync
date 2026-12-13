"""Connection probe use case: Tier 0/1/2 capability checks and their cache.

``ObjectStorage.probe()`` is the port-level probe (the adapter performs the
network work: ``HeadBucket`` + create/list-parts/abort + 0 B PutObject, i.e.
Tier 0 + Tier 1).  Tier 2 ("deep test", a 5 MiB part with a per-part checksum)
is exposed by the adapter as the ``probe_tier(2)`` extension and is used only
when the caller explicitly asks for it (UPLOAD-PIPELINE section 2).

The service owns the policy:

* a fresh success snapshot (``[probe] cache_success``) is reused without any
  network call; startup must not probe;
* a network failure returns an *assumed* S3-standard capability set with
  ``PROBE_UNAVAILABLE`` and caches nothing in the catalog (failure reasons only
  go to the text log); the next upload may retry the probe after
  ``cache_failure``;
* a successful probe -- including ``s3_standard = False`` -- is persisted as
  one ``profile_capabilities`` row plus ``profile_capability_degraded`` child
  rows, replacing the previous snapshot in one transaction (no JSON blob).

Zero Qt, zero SDK; the storage adapter is built by ``storage_factory``.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any, Callable

from ..domain.models import BucketProfile, DegradedCode, ProfileCapability
from ..ports.catalog import CatalogSession, CatalogStore
from ..ports.clock import Clock
from ..ports.events import EventBus
from ..ports.object_storage import (
    AuthError,
    BucketNotFound,
    ObjectStorage,
    StorageCapabilities,
    StorageError,
)
from ..ports.settings import ConfigStore, ProbeSettings

logger = logging.getLogger(__name__)

_STORAGE_FACTORY = Callable[[BucketProfile], ObjectStorage]


class ConnectionProbeService:
    """Runs capability probes and materialises ``profile_capabilities``."""

    def __init__(
        self,
        *,
        storage_factory: _STORAGE_FACTORY,
        catalog: CatalogStore,
        clock: Clock,
        config: ConfigStore,
        bus: EventBus | None = None,
        log: Any | None = None,
    ) -> None:
        self._storage_factory = storage_factory
        self._catalog = catalog
        self._clock = clock
        self._config = config
        self._bus = bus
        self._log = log or logger
        self._failures: dict[int, float] = {}

    # -- cached snapshot ----------------------------------------------
    def cached(self, profile_id: int) -> StorageCapabilities | None:
        """The last persisted snapshot, regardless of age (no network)."""
        row = self._read(profile_id)
        return self._project(row) if row is not None else None

    def _read(self, profile_id: int) -> ProfileCapability | None:
        with self._catalog.read() as session:
            return session.capabilities.get(profile_id)

    def is_fresh(
        self, capabilities: StorageCapabilities | None, settings: ProbeSettings | None = None
    ) -> bool:
        if capabilities is None or capabilities.probed_at is None:
            return False
        settings = settings or self._config.load().probe
        age = (self._clock.now() - capabilities.probed_at).total_seconds()
        return age <= settings.cache_success

    @staticmethod
    def usable(capabilities: StorageCapabilities) -> bool:
        """``s3_standard = False`` hard-rejects a profile (UPLOAD-PIPELINE §2)."""
        return bool(capabilities.s3_standard and capabilities.multipart)

    # -- probing -------------------------------------------------------
    def probe(
        self,
        profile: BucketProfile,
        *,
        tier: int = 1,
        force: bool = False,
    ) -> StorageCapabilities:
        """Run (or reuse) a capability probe for ``profile``.

        ``tier`` is ``1`` (default) or ``2`` (deep test).  ``force`` ignores the
        success cache but still records a new snapshot.
        """
        if profile.id is None:
            raise ValueError("probe requires a persisted profile")
        settings = self._config.load().probe
        if not force:
            cached = self.cached(profile.id)
            if tier <= 1 and self.is_fresh(cached, settings):
                return cached  # type: ignore[return-value]
            failed_at = self._failures.get(profile.id)
            if failed_at is not None and (
                self._clock.monotonic() - failed_at
            ) < settings.cache_failure:
                return self._assumed(settings)
        storage = self._storage_factory(profile)
        try:
            capabilities = self._run_probe(storage, tier)
        except (AuthError, BucketNotFound):
            # Configuration/credential errors are not "degraded" -- the caller
            # must show them (credential.* / upload.err.auth).
            raise
        except StorageError as exc:
            self._failures[int(profile.id)] = self._clock.monotonic()
            self._log.warning(
                "probe failed profile_id=%s endpoint=%s code=%s",
                profile.id,
                _host_only(profile.endpoint),
                getattr(exc, "code", "STORAGE_ERROR"),
            )
            return self._assumed(settings)
        capabilities = replace(
            capabilities,
            probe_version=settings.probe_version,
            probed_at=self._clock.now(),
        )
        self._persist(profile.id, capabilities)
        self._failures.pop(int(profile.id), None)
        return capabilities

    def _run_probe(self, storage: ObjectStorage, tier: int) -> StorageCapabilities:
        if tier >= 2:
            runner = getattr(storage, "probe_tier", None)
            if callable(runner):
                return runner(2)
        return storage.probe()

    def _assumed(self, settings: ProbeSettings) -> StorageCapabilities:
        """S3-standard assumption used while the backend is unreachable."""
        return StorageCapabilities(
            s3_standard=True,
            sha256_single_put=True,
            sha256_multipart_part=True,
            multipart=True,
            degraded=(DegradedCode.PROBE_UNAVAILABLE,),
            probe_version=settings.probe_version,
            probed_at=None,
        )

    def _persist(self, profile_id: int, capabilities: StorageCapabilities) -> None:
        row = ProfileCapability(
            profile_id=int(profile_id),
            probed_at=capabilities.probed_at or self._clock.now(),
            s3_standard=bool(capabilities.s3_standard),
            sha256_single_put=bool(capabilities.sha256_single_put),
            sha256_multipart_part=bool(capabilities.sha256_multipart_part),
            multipart=bool(capabilities.multipart),
            probe_version=int(capabilities.probe_version),
            degraded_codes=tuple(
                sorted(_code_value(code) for code in capabilities.degraded)
            ),
        )

        def tx(session: CatalogSession) -> None:
            current = session.capabilities.get(int(profile_id))
            session.capabilities.replace(
                row,
                expected_revision=current.revision if current is not None else None,
            )

        self._catalog.write(tx)

    @staticmethod
    def _project(row: ProfileCapability) -> StorageCapabilities:
        degraded: list[DegradedCode] = []
        for code in row.degraded_codes:
            try:
                degraded.append(DegradedCode(code))
            except ValueError:
                # A future/unknown code must not turn into an error: treat the
                # snapshot as partial (strict read rules, UPLOAD-PIPELINE §1).
                degraded.append(DegradedCode.PROBE_PARTIAL)
        return StorageCapabilities(
            s3_standard=bool(row.s3_standard),
            sha256_single_put=bool(row.sha256_single_put),
            sha256_multipart_part=bool(row.sha256_multipart_part),
            multipart=bool(row.multipart),
            degraded=tuple(degraded),
            probe_version=int(row.probe_version),
            probed_at=row.probed_at,
        )


def _code_value(code: Any) -> str:
    return code.value if isinstance(code, DegradedCode) else str(code)


def _host_only(endpoint: str) -> str:
    """Redact userinfo/path from an endpoint (only host+port may be logged)."""
    text = endpoint.split("://", 1)[-1]
    host = text.split("/", 1)[0]
    return host.rsplit("@", 1)[-1]


__all__ = ["ConnectionProbeService"]
