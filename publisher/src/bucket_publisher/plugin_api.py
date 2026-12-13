"""Frozen plugin public surface, API v1 (PLUGIN-CONTRACT sections 2 and 6).

This module is the *only* place a plugin author needs to import from, and the
only plugin-facing module the host freezes. It imports neither PySide6 nor
``sqlite3`` (nor any database or network module): UI types are structural
``object`` Protocols, so the contract can be imported headless and on Linux.

Layout:

* ``ports/plugin_extensions.py`` holds the eight extension-point protocols and
  every descriptor dataclass (it may only import ``domain`` + the standard
  library, see ARCHITECTURE section 3). Everything public there is re-exported
  here, so ``from bucket_publisher.plugin_api import PluginContext`` works.
* This module adds what needs a sibling port — ``StorageBackendPlugin``, whose
  signatures mention ``ObjectStorage``/``StorageCapabilities`` — plus the two
  contract exceptions and the ``redact`` helper.

Nothing else may be added to v1 without a new ``PLUGIN_API_VERSION``.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .constants import APP_VERSION, PLUGIN_API_VERSION
from .domain.models import BucketProfile
from .ports.credentials import CredentialHandle
from .ports.object_storage import (
    ByteSource,
    ObjectKey,
    ObjectStorage,
    RemoteObjectMeta,
    RemotePart,
    Sha256,
    StorageCapabilities,
)
from .ports.plugin_extensions import (  # noqa: F401  (re-exported API surface)
    KNOWN_CAPABILITIES,
    KNOWN_PERMISSIONS,
    STATE_REASONS,
    CancelToken,
    DeactivateReason,
    ExportArtifact,
    ExportOptions,
    ExtensionPoint,
    FetchedFile,
    HostInfo,
    LifecycleHooks,
    ParseOutcome,
    Plugin,
    PluginContext,
    PluginEvents,
    PluginLogger,
    PluginManifest,
    PluginPaths,
    PluginSettings,
    PluginState,
    ProgressSink,
    ScanResult,
    SelectionSnapshot,
    SettingField,
    SettingsSectionDescriptor,
    SourceDescriptor,
    SourceHint,
    SourceProviderPlugin,
    SourceRef,
    Translator,
    UiActionDescriptor,
    UiActionPlugin,
    UiPageDescriptor,
    UiPagePlugin,
    UiPluginHost,
    UiSnapshot,
    ValidateContext,
    ValidatorPlugin,
    ExporterPlugin,
    SettingsSectionPlugin,
)
from .ports.plugin_extensions import PLUGIN_API_VERSION as _API_VERSION_FROM_PORTS

# The documented integer lives in ``constants`` for the host; the port copy
# exists so that ``ports`` stays importable from ``domain``-only consumers.
# They must never drift apart (frozen API, section 8).
if PLUGIN_API_VERSION != _API_VERSION_FROM_PORTS:  # pragma: no cover - import guard
    raise RuntimeError(
        "plugin API version mismatch between constants and ports/plugin_extensions"
    )

PLUGIN_API = PLUGIN_API_VERSION

__all__ = [
    "APP_VERSION",
    "PLUGIN_API_VERSION",
    "PLUGIN_API",
    "BucketProfile",
    "ByteSource",
    "CancelToken",
    "ContractMismatch",
    "CredentialHandle",
    "DeactivateReason",
    "ExportArtifact",
    "ExportOptions",
    "ExporterPlugin",
    "ExtensionPoint",
    "FetchedFile",
    "HostInfo",
    "KNOWN_CAPABILITIES",
    "KNOWN_PERMISSIONS",
    "KnownSecretRegistry",
    "LifecycleHooks",
    "ObjectKey",
    "ObjectStorage",
    "ParseOutcome",
    "Plugin",
    "PluginContext",
    "PluginEvents",
    "PluginLogger",
    "PluginManifest",
    "PluginPaths",
    "PluginSettings",
    "PluginState",
    "ProbeResult",
    "ProgressSink",
    "RegistrationClosedError",
    "RemoteObjectMeta",
    "RemotePart",
    "STATE_REASONS",
    "ScanResult",
    "SelectionSnapshot",
    "SettingField",
    "SettingsSectionDescriptor",
    "SettingsSectionPlugin",
    "Sha256",
    "SourceDescriptor",
    "SourceHint",
    "SourceProviderPlugin",
    "SourceRef",
    "StorageBackendPlugin",
    "StorageCapabilities",
    "Translator",
    "UiActionDescriptor",
    "UiActionPlugin",
    "UiPageDescriptor",
    "UiPagePlugin",
    "UiPluginHost",
    "UiSnapshot",
    "ValidateContext",
    "ValidatorPlugin",
    "clear_known_secrets",
    "redact",
    "register_secret",
]


# ---------------------------------------------------------------------------
# Contract violations
# ---------------------------------------------------------------------------


class ContractMismatch(RuntimeError):
    """A plugin registered an extension point its manifest never declared.

    Raised *during* ``activate`` (PLUGIN-CONTRACT section 3), which the host
    turns into a ``quarantined`` plugin plus ``plugin.error.contract_mismatch``.
    It is a programming error in the plugin, never a host bug.
    """

    code = "plugin.error.contract_mismatch"

    def __init__(self, point: ExtensionPoint | str, *, plugin_id: str = "") -> None:
        self.point = str(point)
        self.plugin_id = plugin_id
        super().__init__(
            f"{code_str(self.point)} registered but not declared in the manifest"
            + (f" (plugin {plugin_id})" if plugin_id else "")
        )


def code_str(point: str) -> str:
    """Small helper so ``ContractMismatch`` messages stay greppable."""
    return f"extension point '{point}'"


class RegistrationClosedError(RuntimeError):
    """``register_*`` was called after ``activate`` returned (section 2.1)."""

    code = "plugin.error.registration_closed"

    def __init__(self, point: ExtensionPoint | str = "") -> None:
        self.point = str(point)
        super().__init__(
            "the plugin registry is closed; register_* is only valid inside activate()"
        )


# ---------------------------------------------------------------------------
# storage_backend: the one protocol that needs sibling ports
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Outcome of a Tier-0/1 connection probe (storage_backend, section 2.2)."""

    ok: bool
    capabilities: StorageCapabilities | None = None
    error_code: str | None = None


@runtime_checkable
class StorageBackendPlugin(Protocol):
    """Provide an ``ObjectStorage`` implementation plus its capabilities.

    Signatures are verbatim PLUGIN-CONTRACT section 2.2; ``probe``/``open`` and
    every returned object method run on ``T-worker`` (up to
    ``max_parts_in_flight`` in parallel), so the plugin owns its client and its
    thread safety.
    """

    backend_id: str
    display_name_key: str

    def capabilities(self, profile: BucketProfile) -> StorageCapabilities: ...

    def probe(
        self,
        profile: BucketProfile,
        *,
        creds: CredentialHandle,
        cancel: CancelToken,
    ) -> ProbeResult: ...

    def open(
        self,
        profile: BucketProfile,
        *,
        creds: CredentialHandle,
        cancel: CancelToken,
    ) -> ObjectStorage: ...


# ---------------------------------------------------------------------------
# redact(): the single redaction rule used by log, diagnostics and export
# ---------------------------------------------------------------------------

REDACTED = "***"

#: Header-style names that always carry material (section 9.4 rule 2).
_REDACT_HEADER_RE = re.compile(
    r"(?i)\b(authorization|cookie|set-cookie|x-amz-security-token)\b\s*[:=]\s*[^\r\n]+"
)
#: Presigned-URL query keys (rule 3).
_REDACT_QUERY_RE = re.compile(
    r"(?i)(x-amz-signature|x-amz-credential|x-amz-security-token|x-amz-signedheaders)=([^&\s\"']+)"
)
#: key=value / key: value shapes (rule 4).
_REDACT_KV_RE = re.compile(
    r"(?i)((?:secret|token|password|access[_-]?key)[^=:\s]*)[=:]\s*\S+"
)
#: Long base64-ish or hex runs (rule 5); entropy is checked separately.
_REDACT_BASE64_RE = re.compile(r"(?<!\S)[A-Za-z0-9+/]{40,}={0,2}(?!\S)")
_REDACT_HEX_RE = re.compile(r"(?<!\S)[0-9a-fA-F]{40,}(?!\S)")

_MIN_ENTROPY_CHARS = 8


def _looks_high_entropy(candidate: str) -> bool:
    """Cheap entropy heuristic: long *and* not a long run of one/two characters."""
    return len(set(candidate)) >= _MIN_ENTROPY_CHARS


class KnownSecretRegistry:
    """Secrets seen this run, matched literally before any pattern (rule 1)."""

    def __init__(self) -> None:
        self._values: set[str] = set()
        self._lock = threading.Lock()

    def add(self, value: str | bytes | None) -> None:
        if value is None:
            return
        if isinstance(value, bytes):
            text = value.decode("utf-8", "replace")
        else:
            text = str(value)
        if not text or text == REDACTED:
            return
        with self._lock:
            self._values.add(text)

    def clear(self) -> None:
        with self._lock:
            self._values.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._values)

    def values_longest_first(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(sorted(self._values, key=len, reverse=True))


_KNOWN_SECRETS = KnownSecretRegistry()


def register_secret(value: str | bytes | None) -> None:
    """Remember a secret literal so :func:`redact` can mask it exactly."""
    _KNOWN_SECRETS.add(value)


def clear_known_secrets() -> None:
    """Forget every remembered secret (used by tests between cases)."""
    _KNOWN_SECRETS.clear()


def redact(text: str | bytes | object) -> str:
    """Mask credentials in ``text``; idempotent, never raises (section 9.4).

    Order of rules: known secret literals (longest first), Authorization/Cookie/
    ``X-Amz-Security-Token`` headers, presigned-URL query values, generic
    ``secret|token|password|access_key`` ``key=value`` pairs, and finally long
    high-entropy base64/hex runs. The placeholder is always ``***`` so applying
    the function twice yields the same string as applying it once.
    """
    if text is None:
        return ""
    if isinstance(text, bytes):
        try:
            value = text.decode("utf-8", "replace")
        except Exception:  # pragma: no cover - bytes.decode with replace is total
            return REDACTED
    elif isinstance(text, str):
        value = text
    else:
        try:
            value = str(text)
        except Exception:  # pragma: no cover - object.__str__ may raise
            return REDACTED
    if not value:
        return ""

    result = value
    try:
        for secret in _KNOWN_SECRETS.values_longest_first():
            if secret in result:
                result = result.replace(secret, REDACTED)
        result = _REDACT_HEADER_RE.sub(
            lambda m: f"{m.group(1)}: {REDACTED}", result
        )
        result = _REDACT_QUERY_RE.sub(
            lambda m: f"{m.group(1)}={REDACTED}", result
        )
        result = _REDACT_KV_RE.sub(
            lambda m: f"{m.group(1)}={REDACTED}", result
        )
        result = _REDACT_BASE64_RE.sub(
            lambda m: REDACTED if _looks_high_entropy(m.group(0)) else m.group(0),
            result,
        )
        result = _REDACT_HEX_RE.sub(
            lambda m: REDACTED if _looks_high_entropy(m.group(0)) else m.group(0),
            result,
        )
    except Exception:  # pragma: no cover - redaction must never propagate
        return REDACTED
    return result
