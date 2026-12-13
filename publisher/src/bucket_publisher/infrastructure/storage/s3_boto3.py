"""boto3 implementation of the ``ObjectStorage`` port.

This is the *only* module in the publisher that imports boto3/botocore.  It
translates the frozen port (``ports/object_storage.py``) into S3 calls and maps
every ``ClientError`` code onto a port exception -- botocore types never leave
this file (UPLOAD-PIPELINE section 1/7).

Design points:

* path-style addressing and endpoint override come from the ``BucketProfile``;
* ``Config`` disables botocore retries (``total_max_attempts=1``) so the engine
  owns retry accounting, and sizes ``connect_timeout``/``read_timeout``/
  ``max_pool_connections`` from ``UploadSettings``; ``read_timeout`` is a
  function of the part size (appendix A);
* SHA-256 crosses the wire as ``x-amz-checksum-sha256`` and is base64-encoded
  only at this boundary; automatic CRC32 checksums are disabled
  (``request_checksum_calculation="when_required"``);
* no credential, ``Authorization`` header or ``X-Amz-*`` value is ever logged;
  :func:`redact` is provided for diagnostic text.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Mapping, Sequence

import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectTimeoutError,
    ConnectionClosedError,
    EndpointConnectionError,
    NoCredentialsError,
    ProxyConnectionError,
    ReadTimeoutError,
    SSLError,
)

from ...domain.models import BucketProfile, ChecksumLevel, DegradedCode
from ...ports.clock import Clock
from ...ports.credentials import CredentialHandle
from ...ports.object_storage import (
    AuthError,
    BucketNotFound,
    ByteSource,
    ChecksumMismatch,
    EntityTooLarge,
    InvalidPart,
    InvalidPartOrder,
    NoSuchUpload,
    ObjectKey,
    ObjectNotFound,
    PartPage,
    RateLimited,
    RemoteObjectMeta,
    RemotePart,
    Sha256,
    StorageCapabilities,
    StorageError,
    StorageUnavailable,
    TooManyParts,
    UnsupportedCapability,
)
from ...ports.settings import UploadSettings

MIB = 1024 * 1024
PROBE_PART_SIZE = 5 * MIB
PROBE_PREFIX = ".bucket-sync-probe/"

_REDACT_RE = re.compile(r"(?i)\b(x-amz-[a-z0-9-]+)\b\s*[:=]\s*[^\s,;]+")
_AUTHORIZATION_RE = re.compile(r"(?im)^\s*authorization\s*:[^\r\n]*")


def _close_quietly(body: Any) -> None:
    """Close a ByteSource handle after boto3 finished reading it.

    ``ByteSource.open`` returns a fresh file object per attempt; the adapter
    owns that object and must release it, otherwise Windows keeps the local
    file locked (and a long multipart upload leaks one handle per part).
    """
    close = getattr(body, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # pragma: no cover - cleanup only
            pass


def redact(text: str) -> str:
    """Remove credential-bearing header values from free-form diagnostic text."""
    text = _AUTHORIZATION_RE.sub("Authorization: <redacted>", text)
    return _REDACT_RE.sub(lambda match: f"{match.group(1)}=<redacted>", text)


class _SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc)

    def monotonic(self) -> float:
        return time.monotonic()


class _BytesSource:
    """In-memory ``ByteSource`` for probes (single-use content, re-openable)."""

    __slots__ = ("_data",)

    def __init__(self, data: bytes) -> None:
        self._data = data

    @property
    def size(self) -> int:
        return len(self._data)

    def open(self, offset: int, length: int) -> io.BytesIO:
        return io.BytesIO(self._data[offset : offset + length])


def _b64_sha256(value: str) -> str:
    return base64.b64encode(bytes.fromhex(value)).decode("ascii")


def _hex_from_b64(value: str | None) -> str | None:
    if not value:
        return None
    try:
        raw = base64.b64decode(value, validate=True)
    except Exception:
        return None
    if len(raw) != 32:
        return None
    return raw.hex()


def _clean_etag(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip('"')


def _parse_retry_after(value: str | None, now: datetime) -> float | None:
    if not value:
        return None
    try:
        seconds = float(value)
        return max(0.0, seconds)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - now).total_seconds())


def _headers(exc: ClientError) -> Mapping[str, str]:
    metadata = exc.response.get("ResponseMetadata", {})
    raw = metadata.get("HTTPHeaders") or {}
    return {str(key).lower(): str(value) for key, value in raw.items()}


def _map_client_error(exc: ClientError, operation: str) -> StorageError:
    """Map one botocore ``ClientError`` to the port exception table."""
    response = exc.response or {}
    error = response.get("Error") or {}
    code = str(error.get("Code") or "")
    message = str(error.get("Message") or "")
    status = int((response.get("ResponseMetadata") or {}).get("HTTPStatusCode") or 0)
    detail = redact(f"{operation}: {code}: {message}")
    lowered = f"{code} {message}".lower()
    now = datetime.now(timezone.utc)
    retry_after = _parse_retry_after(_headers(exc).get("retry-after"), now)

    if code in {"SlowDown", "Throttling", "ThrottlingException", "RequestLimitExceeded", "TooManyRequests"}:
        return RateLimited(detail, retry_after=retry_after or _parse_retry_after(_headers(exc).get("x-amz-retry-after"), now))
    if code in {
        "InternalError",
        "ServiceUnavailable",
        "BadGateway",
        "GatewayTimeout",
        "RequestTimeout",
        "RequestTimeoutException",
        "KMS.DisabledException",
        "KMS.InvalidKeyUsageException",
        "KMS.KMSInvalidStateException",
        "InvalidEncryptionAlgorithmError",
    }:
        return StorageUnavailable(detail)
    if code == "NoSuchUpload":
        return NoSuchUpload(detail)
    if code == "InvalidPart":
        return InvalidPart(detail)
    if code == "InvalidPartOrder":
        return InvalidPartOrder(detail)
    if code == "EntityTooSmall":
        return InvalidPart(detail)
    if code in {"EntityTooLarge", "InvalidPartNumber"}:
        return EntityTooLarge(detail)
    if code == "TooManyParts":
        return TooManyParts(detail)
    if code in {"BadDigest", "XAmzContentSHA256Mismatch", "InvalidDigest", "XAmzContentMD5Mismatch"}:
        return ChecksumMismatch(detail)
    if code in {"NoSuchBucket", "NoSuchBucketPolicy"}:
        return BucketNotFound(detail)
    if code in {
        "AccessDenied",
        "AccessDeniedException",
        "SignatureDoesNotMatch",
        "InvalidAccessKeyId",
        "ExpiredToken",
        "ExpiredTokenException",
        "TokenRefreshRequired",
        "RequestTimeTooSkewed",
        "PermanentRedirect",
        "AuthorizationHeaderMalformed",
        "InvalidToken",
        "IllegalLocationConstraintException",
    }:
        return AuthError(detail)
    if code == "NotImplemented":
        return UnsupportedCapability(detail)
    if code in {"InvalidRequest", "InvalidArgument", "InvalidParameterValue"}:
        if "checksum" in lowered or "x-amz-checksum" in lowered:
            return UnsupportedCapability(detail)
        return StorageError(detail)
    if status == 429:
        return RateLimited(detail, retry_after=retry_after)
    if status >= 500:
        return StorageUnavailable(detail)
    if status == 403:
        return AuthError(detail)
    if status == 404:
        if operation == "head_bucket":
            return BucketNotFound(detail)
        return ObjectNotFound(detail)
    return StorageError(detail)


class S3ObjectStorage:
    """``ObjectStorage`` adapter for the active bucket profile."""

    def __init__(
        self,
        profile: BucketProfile,
        credentials: CredentialHandle,
        settings: UploadSettings,
        *,
        clock: Clock | None = None,
        client: Any | None = None,
        session_factory: Callable[..., Any] | None = None,
        log: Any | None = None,
    ) -> None:
        self._profile = profile
        self._credentials = credentials
        self._settings = settings
        self._clock = clock or _SystemClock()
        self._client_override = client
        self._session_factory = session_factory or boto3.session.Session
        self._log = log
        self._local = threading.local()

    # -- client construction ------------------------------------------
    def _client(self, *, part_size: int | None = None) -> Any:
        if self._client_override is not None:
            return self._client_override
        timeout = self._settings.read_timeout_for(part_size or self._settings.part_size)
        cache = getattr(self._local, "clients", None)
        if cache is None:
            cache = {}
            self._local.clients = cache
        key = float(timeout)
        client = cache.get(key)
        if client is not None:
            return client
        session = self._session_factory(
            aws_access_key_id=self._credentials.access_key,
            aws_secret_access_key=self._credentials.secret_key,
            aws_session_token=self._credentials.session_token,
            region_name=self._profile.region or None,
        )
        config = self._build_config(timeout)
        client = session.client(
            "s3",
            endpoint_url=self._profile.endpoint or None,
            region_name=self._profile.region or None,
            config=config,
        )
        cache[key] = client
        return client

    def _build_config(self, read_timeout: float) -> Config:
        options: dict[str, Any] = {
            "connect_timeout": float(self._settings.connect_timeout),
            "read_timeout": float(read_timeout),
            "max_pool_connections": int(self._settings.max_parts_in_flight) + 4,
            "tcp_keepalive": True,
            "retries": {"total_max_attempts": 1, "mode": "standard"},
            "s3": {
                "addressing_style": "path" if self._profile.path_style else "auto"
            },
            "signature_version": "s3v4",
            "request_checksum_calculation": "when_required",
            "response_checksum_validation": "when_required",
        }
        try:
            return Config(**options)
        except TypeError:  # pragma: no cover - older botocore without the knobs
            options.pop("request_checksum_calculation", None)
            options.pop("response_checksum_validation", None)
            return Config(**options)

    def _call(self, operation: str, fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except ClientError as exc:
            raise _map_client_error(exc, operation) from exc
        except NoCredentialsError as exc:
            raise AuthError(redact(str(exc))) from exc
        except (
            EndpointConnectionError,
            ConnectTimeoutError,
            ReadTimeoutError,
            ConnectionClosedError,
            ProxyConnectionError,
            SSLError,
        ) as exc:
            raise StorageUnavailable(redact(str(exc))) from exc
        except BotoCoreError as exc:
            raise StorageUnavailable(redact(str(exc))) from exc

    # -- helpers -------------------------------------------------------
    def _bucket(self) -> str:
        return self._profile.bucket

    def _probe_key(self, suffix: str) -> str:
        return f"{PROBE_PREFIX}{self._profile.bucket}-{suffix}"

    def _head(self, key: str, *, operation: str = "head_object") -> Any:
        client = self._client()

        def call() -> Any:
            return client.head_object(
                Bucket=self._bucket(), Key=key, ChecksumMode="ENABLED"
            )

        try:
            return self._call(operation, call)
        except ObjectNotFound:
            return None

    @staticmethod
    def _meta(
        key: str,
        *,
        size: int,
        etag: str | None,
        sha256: str | None,
        level: ChecksumLevel,
        content_type: str | None = None,
        last_modified: datetime | None = None,
    ) -> RemoteObjectMeta:
        return RemoteObjectMeta(
            key=ObjectKey(key),
            size=size,
            etag=etag,
            sha256=Sha256(sha256) if sha256 else None,
            checksum_level=level,
            content_type=content_type,
            last_modified=last_modified,
        )

    # -- ObjectStorage -------------------------------------------------
    def probe(self) -> StorageCapabilities:
        return self.probe_tier(1)

    def probe_tier(self, tier: int) -> StorageCapabilities:
        """Tier 0 + Tier 1; ``tier >= 2`` also uploads one 5 MiB part."""
        tier = 2 if int(tier) >= 2 else 1
        client = self._client()
        self._call(
            "head_bucket", lambda: client.head_bucket(Bucket=self._bucket())
        )
        degraded: list[DegradedCode] = []
        s3_standard = True
        multipart = False
        sha256_multipart = False
        multipart_key = self._probe_key("multipart")
        upload_id: str | None = None
        try:
            try:
                response = self._call(
                    "create_multipart_upload",
                    lambda: client.create_multipart_upload(
                        Bucket=self._bucket(),
                        Key=multipart_key,
                        ChecksumAlgorithm="SHA256",
                    ),
                )
                multipart = True
                sha256_multipart = True
            except UnsupportedCapability:
                try:
                    response = self._call(
                        "create_multipart_upload",
                        lambda: client.create_multipart_upload(
                            Bucket=self._bucket(), Key=multipart_key
                        ),
                    )
                    multipart = True
                    degraded.append(DegradedCode.CHECKSUM_MULTIPART_UNSUPPORTED)
                except UnsupportedCapability:
                    s3_standard = False
                    degraded.append(DegradedCode.PROBE_PARTIAL)
                    response = None
            upload_id = (response or {}).get("UploadId")
            if upload_id:
                try:
                    page = self.list_parts(ObjectKey(multipart_key), upload_id)
                    if page.parts:
                        degraded.append(DegradedCode.PROBE_PARTIAL)
                except UnsupportedCapability:
                    degraded.append(DegradedCode.PROBE_LIST_PARTS_MISSING)
                except StorageError as exc:
                    if getattr(exc, "retryable", False):
                        raise
                    degraded.append(DegradedCode.PROBE_LIST_PARTS_MISSING)
                if tier >= 2 and multipart and sha256_multipart:
                    payload = b"\x00" * PROBE_PART_SIZE
                    digest = hashlib.sha256(payload).hexdigest()
                    try:
                        self.upload_part(
                            ObjectKey(multipart_key),
                            upload_id,
                            1,
                            _BytesSource(payload),
                            length=len(payload),
                            sha256=Sha256(digest),
                        )
                    except UnsupportedCapability:
                        sha256_multipart = False
                        degraded.append(
                            DegradedCode.CHECKSUM_MULTIPART_UNSUPPORTED
                        )
        finally:
            if upload_id:
                try:
                    client.abort_multipart_upload(
                        Bucket=self._bucket(), Key=multipart_key, UploadId=upload_id
                    )
                except Exception:  # pragma: no cover - best effort cleanup
                    pass

        sha256_single = False
        put_key = self._probe_key("put")
        empty_sha = hashlib.sha256(b"").hexdigest()
        try:
            try:
                self.put_object(
                    ObjectKey(put_key),
                    _BytesSource(b""),
                    length=0,
                    sha256=Sha256(empty_sha),
                    content_type="application/octet-stream",
                )
                sha256_single = True
            except UnsupportedCapability:
                degraded.append(DegradedCode.CHECKSUM_SINGLE_PUT_UNSUPPORTED)
                try:
                    self.put_object(
                        ObjectKey(put_key),
                        _BytesSource(b""),
                        length=0,
                        sha256=None,
                        content_type="application/octet-stream",
                    )
                except UnsupportedCapability:
                    s3_standard = False
                    degraded.append(DegradedCode.PROBE_PARTIAL)
        finally:
            try:
                client.delete_object(Bucket=self._bucket(), Key=put_key)
            except Exception:  # pragma: no cover - best effort cleanup
                pass

        deduped = tuple(dict.fromkeys(degraded))
        return StorageCapabilities(
            s3_standard=s3_standard,
            sha256_single_put=sha256_single,
            sha256_multipart_part=sha256_multipart,
            multipart=multipart,
            degraded=deduped,
            probe_version=1,
            probed_at=self._clock.now(),
        )

    def head_or_none(self, key: ObjectKey) -> RemoteObjectMeta | None:
        response = self._head(str(key))
        if response is None:
            return None
        size = int(response.get("ContentLength") or 0)
        etag = _clean_etag(response.get("ETag"))
        checksum = _hex_from_b64(response.get("ChecksumSHA256"))
        checksum_type = str(response.get("ChecksumType") or "").upper()
        if checksum is not None and (checksum_type == "COMPOSITE" or (etag and "-" in etag)):
            level = ChecksumLevel.COMPOSITE
        elif checksum is not None:
            level = ChecksumLevel.FULL_OBJECT
        else:
            level = ChecksumLevel.NONE
        return self._meta(
            str(key),
            size=size,
            etag=etag,
            sha256=checksum,
            level=level,
            content_type=response.get("ContentType"),
            last_modified=response.get("LastModified"),
        )

    def list(
        self,
        prefix: str = "",
        after: str | None = None,
        limit: int = 1000,
    ) -> list[RemoteObjectMeta]:
        client = self._client()
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket(),
            "MaxKeys": max(1, min(int(limit), 1000)),
        }
        if prefix:
            kwargs["Prefix"] = prefix
        if after is not None:
            kwargs["StartAfter"] = after
        response = self._call(
            "list_objects_v2", lambda: client.list_objects_v2(**kwargs)
        )
        result = []
        for item in response.get("Contents") or ():
            result.append(
                self._meta(
                    str(item.get("Key") or ""),
                    size=int(item.get("Size") or 0),
                    etag=_clean_etag(item.get("ETag")),
                    sha256=None,
                    level=ChecksumLevel.NONE,
                    last_modified=item.get("LastModified"),
                )
            )
        return result

    def put_object(
        self,
        key: ObjectKey,
        src: ByteSource,
        *,
        length: int,
        sha256: Sha256 | None,
        content_type: str,
    ) -> RemoteObjectMeta:
        client = self._client(part_size=int(length) or None)
        body: Any = b"" if length == 0 else src.open(0, int(length))
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket(),
            "Key": str(key),
            "Body": body,
            "ContentLength": int(length),
            "ContentType": content_type,
        }
        if sha256 is not None:
            kwargs["ChecksumSHA256"] = _b64_sha256(str(sha256))
        try:
            response = self._call(
                "put_object", lambda: client.put_object(**kwargs)
            )
        finally:
            _close_quietly(body)
        return self._meta(
            str(key),
            size=int(length),
            etag=_clean_etag(response.get("ETag")),
            sha256=str(sha256) if sha256 is not None else None,
            level=ChecksumLevel.FULL_OBJECT if sha256 is not None else ChecksumLevel.NONE,
            content_type=content_type,
            last_modified=self._clock.now(),
        )

    def create_multipart(
        self,
        key: ObjectKey,
        *,
        content_type: str,
        checksum: bool,
    ) -> str:
        client = self._client()
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket(),
            "Key": str(key),
            "ContentType": content_type,
        }
        if checksum:
            kwargs["ChecksumAlgorithm"] = "SHA256"
        response = self._call(
            "create_multipart_upload",
            lambda: client.create_multipart_upload(**kwargs),
        )
        upload_id = response.get("UploadId")
        if not upload_id:
            raise StorageError("CreateMultipartUpload returned no UploadId")
        return str(upload_id)

    def upload_part(
        self,
        key: ObjectKey,
        upload_id: str,
        part_number: int,
        src: ByteSource,
        *,
        length: int,
        sha256: Sha256 | None,
    ) -> RemotePart:
        client = self._client(part_size=int(length) or None)
        body: Any = b"" if length == 0 else src.open(0, int(length))
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket(),
            "Key": str(key),
            "UploadId": upload_id,
            "PartNumber": int(part_number),
            "Body": body,
            "ContentLength": int(length),
        }
        if sha256 is not None:
            kwargs["ChecksumSHA256"] = _b64_sha256(str(sha256))
        try:
            response = self._call(
                "upload_part", lambda: client.upload_part(**kwargs)
            )
        finally:
            _close_quietly(body)
        return RemotePart(
            part_number=int(part_number),
            etag=_clean_etag(response.get("ETag")),
            checksum_sha256=Sha256(str(sha256)) if sha256 is not None else None,
            size=int(length),
        )

    def list_parts(
        self,
        key: ObjectKey,
        upload_id: str,
        marker: str | None = None,
    ) -> PartPage:
        client = self._client()
        part_marker: int | None = None
        if marker is not None:
            try:
                part_marker = int(marker)
            except ValueError as exc:
                raise StorageError("ListParts marker must be numeric") from exc
        kwargs: dict[str, Any] = {
            "Bucket": self._bucket(),
            "Key": str(key),
            "UploadId": upload_id,
            "MaxParts": 1000,
        }
        if part_marker is not None:
            kwargs["PartNumberMarker"] = part_marker
        response = self._call(
            "list_parts", lambda: client.list_parts(**kwargs)
        )
        parts = []
        for item in response.get("Parts") or ():
            parts.append(
                RemotePart(
                    part_number=int(item.get("PartNumber") or 0),
                    etag=_clean_etag(item.get("ETag")),
                    checksum_sha256=(
                        Sha256(_hex_from_b64(item.get("ChecksumSHA256")))
                        if _hex_from_b64(item.get("ChecksumSHA256"))
                        else None
                    ),
                    size=int(item.get("Size") or 0),
                )
            )
        next_marker = response.get("NextPartNumberMarker")
        return PartPage(
            parts=tuple(parts),
            is_truncated=bool(response.get("IsTruncated")),
            next_marker=str(next_marker) if next_marker is not None else None,
        )

    def complete(
        self,
        key: ObjectKey,
        upload_id: str,
        parts: Sequence[RemotePart],
    ) -> RemoteObjectMeta:
        client = self._client()
        uploaded = []
        for part in parts:
            entry: dict[str, Any] = {
                "PartNumber": int(part.part_number),
                "ETag": part.etag or "",
            }
            if part.checksum_sha256:
                entry["ChecksumSHA256"] = _b64_sha256(str(part.checksum_sha256))
            uploaded.append(entry)
        response = self._call(
            "complete_multipart_upload",
            lambda: client.complete_multipart_upload(
                Bucket=self._bucket(),
                Key=str(key),
                UploadId=upload_id,
                MultipartUpload={"Parts": uploaded},
            ),
        )
        checksum = _hex_from_b64(response.get("ChecksumSHA256"))
        return self._meta(
            str(key),
            size=sum(int(part.size) for part in parts),
            etag=_clean_etag(response.get("ETag")),
            sha256=checksum,
            level=ChecksumLevel.COMPOSITE if checksum else ChecksumLevel.NONE,
            last_modified=self._clock.now(),
        )

    def abort(self, key: ObjectKey, upload_id: str) -> None:
        client = self._client()
        self._call(
            "abort_multipart_upload",
            lambda: client.abort_multipart_upload(
                Bucket=self._bucket(), Key=str(key), UploadId=upload_id
            ),
        )


__all__ = ["PROBE_PART_SIZE", "S3ObjectStorage", "redact"]
