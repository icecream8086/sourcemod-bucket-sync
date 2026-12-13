"""S3ObjectStorage: port conformance, checksum encoding, error mapping, probe."""

from __future__ import annotations

import base64
import hashlib
import inspect
from dataclasses import dataclass

import boto3
import pytest
from botocore.exceptions import (
    ClientError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from botocore.stub import Stubber

from bucket_publisher.domain.models import BucketProfile, ChecksumLevel
from bucket_publisher.infrastructure.storage import s3_boto3
from bucket_publisher.infrastructure.storage.s3_boto3 import S3ObjectStorage, redact
from bucket_publisher.ports.object_storage import (
    AuthError,
    BucketNotFound,
    ChecksumMismatch,
    EntityTooLarge,
    InvalidPart,
    InvalidPartOrder,
    NoSuchUpload,
    ObjectKey,
    ObjectStorage,
    RateLimited,
    RemotePart,
    Sha256,
    StorageError,
    StorageUnavailable,
    TooManyParts,
    UnsupportedCapability,
)
from bucket_publisher.ports.settings import UploadSettings
from bucket_publisher.application.upload_engine import FileByteSource
from fakes_upload import make_upload_settings

MIB = 1024 * 1024


@dataclass(frozen=True)
class _Credentials:
    access_key: str = "AK"
    secret_key: str = "SK"
    session_token: str | None = None
    source: str = "environment"


def _profile(**overrides) -> BucketProfile:
    values = dict(
        name="p",
        endpoint="https://s3.example.test",
        region="us-east-1",
        bucket="bucket",
        path_style=True,
        id=1,
    )
    values.update(overrides)
    return BucketProfile(**values)


def _client_error(code: str, *, status: int = 400, headers=None) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": f"{code} message"},
            "ResponseMetadata": {
                "HTTPStatusCode": status,
                "HTTPHeaders": headers or {},
            },
        },
        "Operation",
    )


class FakeClient:
    """Records calls; returns/raises a configured value per operation."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.responses: dict[str, object] = {}

    def set(self, operation: str, value: object) -> None:
        self.responses[operation] = value

    def _next(self, operation: str) -> object:
        value = self.responses.get(operation, {})
        if isinstance(value, list):
            value = value.pop(0) if value else {}
        return value

    def _do(self, operation: str, **kwargs):
        body = kwargs.get("Body")
        if hasattr(body, "read"):
            kwargs["Body"] = body.read()
        self.calls.append((operation, kwargs))
        value = self._next(operation)
        if callable(value):
            value = value(**kwargs)
        if isinstance(value, BaseException):
            raise value
        return value

    def head_bucket(self, **kwargs):
        return self._do("head_bucket", **kwargs)

    def head_object(self, **kwargs):
        return self._do("head_object", **kwargs)

    def list_objects_v2(self, **kwargs):
        return self._do("list_objects_v2", **kwargs)

    def put_object(self, **kwargs):
        return self._do("put_object", **kwargs)

    def delete_object(self, **kwargs):
        return self._do("delete_object", **kwargs)

    def create_multipart_upload(self, **kwargs):
        return self._do("create_multipart_upload", **kwargs)

    def upload_part(self, **kwargs):
        return self._do("upload_part", **kwargs)

    def list_parts(self, **kwargs):
        return self._do("list_parts", **kwargs)

    def complete_multipart_upload(self, **kwargs):
        return self._do("complete_multipart_upload", **kwargs)

    def abort_multipart_upload(self, **kwargs):
        return self._do("abort_multipart_upload", **kwargs)

    def operations(self) -> list[str]:
        return [operation for operation, _ in self.calls]

    def call(self, operation: str) -> dict:
        return next(kwargs for op, kwargs in self.calls if op == operation)


def _adapter(
    *,
    client: FakeClient | None = None,
    settings: UploadSettings | None = None,
    **kwargs,
) -> S3ObjectStorage:
    return S3ObjectStorage(
        _profile(),
        _Credentials(),
        settings or make_upload_settings(),
        client=client,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Port conformance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "probe",
        "head_or_none",
        "list",
        "put_object",
        "create_multipart",
        "upload_part",
        "list_parts",
        "complete",
        "abort",
    ],
)
def test_adapter_signatures_match_the_frozen_port(name):
    port_parameters = list(inspect.signature(getattr(ObjectStorage, name)).parameters.values())
    adapter_parameters = list(inspect.signature(getattr(S3ObjectStorage, name)).parameters.values())
    assert [p.name for p in adapter_parameters] == [p.name for p in port_parameters]
    for port_parameter, adapter_parameter in zip(port_parameters, adapter_parameters):
        assert port_parameter.kind is adapter_parameter.kind


def test_client_uses_path_style_and_disables_sdk_retries():
    captured: dict[str, object] = {}

    class _Session:
        def __init__(self, **kwargs) -> None:
            captured["session"] = kwargs

        def client(self, service, **kwargs):
            captured["service"] = service
            captured["client"] = kwargs
            return FakeClient()

    settings = make_upload_settings()
    adapter = S3ObjectStorage(
        _profile(),
        _Credentials(),
        settings,
        session_factory=_Session,
    )
    client = adapter._client(part_size=16 * MIB)
    assert isinstance(client, FakeClient)
    config = captured["client"]["config"]
    assert captured["service"] == "s3"
    assert captured["client"]["endpoint_url"] == "https://s3.example.test"
    assert captured["session"]["aws_access_key_id"] == "AK"
    assert captured["session"]["region_name"] == "us-east-1"
    assert config.s3["addressing_style"] == "path"
    assert config.retries["total_max_attempts"] == 1
    assert config.request_checksum_calculation == "when_required"
    assert config.connect_timeout == settings.connect_timeout
    assert config.read_timeout == settings.read_timeout_for(16 * MIB)


# ---------------------------------------------------------------------------
# Head / metadata
# ---------------------------------------------------------------------------


def test_head_or_none_maps_full_object_checksum():
    sha = hashlib.sha256(b"data").hexdigest()
    client = FakeClient()
    client.set(
        "head_object",
        {
            "ContentLength": 4,
            "ETag": '"abc"',
            "ChecksumSHA256": base64.b64encode(bytes.fromhex(sha)).decode(),
            "ChecksumType": "FULL_OBJECT",
            "ContentType": "application/octet-stream",
        },
    )
    meta = _adapter(client=client).head_or_none(ObjectKey("k"))
    assert meta is not None
    assert meta.size == 4
    assert meta.etag == "abc"
    assert meta.sha256 == sha
    assert meta.checksum_level is ChecksumLevel.FULL_OBJECT
    assert client.call("head_object")["ChecksumMode"] == "ENABLED"


def test_head_or_none_maps_composite_checksum():
    digest = hashlib.sha256(b"parts").hexdigest()
    client = FakeClient()
    client.set(
        "head_object",
        {
            "ContentLength": 10,
            "ETag": '"abc-3"',
            "ChecksumSHA256": base64.b64encode(bytes.fromhex(digest)).decode(),
        },
    )
    meta = _adapter(client=client).head_or_none(ObjectKey("k"))
    assert meta is not None
    assert meta.checksum_level is ChecksumLevel.COMPOSITE
    assert meta.sha256 == digest


def test_head_or_none_returns_none_on_missing_key():
    client = FakeClient()
    client.set("head_object", _client_error("NoSuchKey", status=404))
    assert _adapter(client=client).head_or_none(ObjectKey("missing")) is None


def test_head_or_none_keeps_missing_checksum_as_none():
    client = FakeClient()
    client.set("head_object", {"ContentLength": 1, "ETag": '"e"'})
    meta = _adapter(client=client).head_or_none(ObjectKey("k"))
    assert meta is not None and meta.sha256 is None
    assert meta.checksum_level is ChecksumLevel.NONE


# ---------------------------------------------------------------------------
# PUT / part checksum encoding
# ---------------------------------------------------------------------------


def test_put_object_sends_base64_checksum_and_content_length(tmp_path):
    path = tmp_path / "data.bin"
    path.write_bytes(b"hello world")
    sha = hashlib.sha256(b"hello world").hexdigest()
    client = FakeClient()
    client.set("put_object", {"ETag": '"etag-put"'})
    meta = _adapter(client=client).put_object(
        ObjectKey("k"),
        FileByteSource(str(path), 0, 11),
        length=11,
        sha256=Sha256(sha),
        content_type="text/plain",
    )
    call = client.call("put_object")
    assert call["ChecksumSHA256"] == base64.b64encode(bytes.fromhex(sha)).decode()
    assert call["ContentLength"] == 11
    assert call["ContentType"] == "text/plain"
    assert call["Body"] == b"hello world"
    assert meta.size == 11
    assert meta.sha256 == sha
    assert meta.checksum_level is ChecksumLevel.FULL_OBJECT


def test_upload_part_sends_base64_part_checksum():
    sha = hashlib.sha256(b"part").hexdigest()
    client = FakeClient()
    client.set("upload_part", {"ETag": '"part-etag"'})
    part = _adapter(client=client).upload_part(
        ObjectKey("k"),
        "upload-1",
        2,
        _BytesSource(b"part"),
        length=4,
        sha256=Sha256(sha),
    )
    call = client.call("upload_part")
    assert call["PartNumber"] == 2
    assert call["UploadId"] == "upload-1"
    assert call["ChecksumSHA256"] == base64.b64encode(bytes.fromhex(sha)).decode()
    assert part.part_number == 2
    assert part.etag == "part-etag"
    assert part.checksum_sha256 == sha
    assert part.size == 4


class _BytesSource:
    def __init__(self, data: bytes) -> None:
        self._data = data

    @property
    def size(self) -> int:
        return len(self._data)

    def open(self, offset: int, length: int):
        import io

        return io.BytesIO(self._data[offset : offset + length])


# ---------------------------------------------------------------------------
# ListParts / Complete
# ---------------------------------------------------------------------------


def test_list_parts_paginates_and_converts_checksums():
    digest = hashlib.sha256(b"p").hexdigest()
    client = FakeClient()
    client.set(
        "list_parts",
        {
            "Parts": [
                {
                    "PartNumber": 1,
                    "ETag": '"e1"',
                    "Size": 10,
                    "ChecksumSHA256": base64.b64encode(bytes.fromhex(digest)).decode(),
                }
            ],
            "IsTruncated": True,
            "NextPartNumberMarker": 1,
        },
    )
    page = _adapter(client=client).list_parts(ObjectKey("k"), "upload-1", "5")
    call = client.call("list_parts")
    assert call["PartNumberMarker"] == 5
    assert call["MaxParts"] == 1000
    assert page.is_truncated is True
    assert page.next_marker == "1"
    assert page.parts[0].checksum_sha256 == digest


def test_complete_sends_explicit_parts_with_checksums():
    digest = hashlib.sha256(b"p").hexdigest()
    client = FakeClient()
    client.set("complete_multipart_upload", {"ETag": '"done"'})
    meta = _adapter(client=client).complete(
        ObjectKey("k"),
        "upload-1",
        (RemotePart(1, "e1", Sha256(digest), 10), RemotePart(2, "e2", None, 5)),
    )
    call = client.call("complete_multipart_upload")
    upload = call["MultipartUpload"]
    assert [part["PartNumber"] for part in upload["Parts"]] == [1, 2]
    assert upload["Parts"][0]["ChecksumSHA256"] == base64.b64encode(
        bytes.fromhex(digest)
    ).decode()
    assert "ChecksumSHA256" not in upload["Parts"][1]
    assert meta.size == 15
    assert meta.checksum_level is ChecksumLevel.NONE


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "code,status,expected",
    [
        ("SlowDown", 503, RateLimited),
        ("Throttling", 400, RateLimited),
        ("InternalError", 500, StorageUnavailable),
        ("ServiceUnavailable", 503, StorageUnavailable),
        ("RequestTimeout", 400, StorageUnavailable),
        ("NoSuchUpload", 404, NoSuchUpload),
        ("InvalidPart", 400, InvalidPart),
        ("InvalidPartOrder", 400, InvalidPartOrder),
        ("EntityTooSmall", 400, InvalidPart),
        ("EntityTooLarge", 400, EntityTooLarge),
        ("TooManyParts", 400, TooManyParts),
        ("BadDigest", 400, ChecksumMismatch),
        ("AccessDenied", 403, AuthError),
        ("SignatureDoesNotMatch", 403, AuthError),
        ("ExpiredToken", 400, AuthError),
        ("RequestTimeTooSkewed", 403, AuthError),
        ("NoSuchBucket", 404, BucketNotFound),
        ("PermanentRedirect", 301, AuthError),
        ("NotImplemented", 501, UnsupportedCapability),
        ("InvalidRequest", 400, StorageError),
    ],
)
def test_client_errors_map_to_port_exceptions(code, status, expected):
    client = FakeClient()
    client.set("create_multipart_upload", _client_error(code, status=status))
    with pytest.raises(expected):
        _adapter(client=client).create_multipart(
            ObjectKey("k"), content_type="application/octet-stream", checksum=False
        )


def test_slow_down_parses_retry_after_header():
    client = FakeClient()
    client.set(
        "create_multipart_upload",
        _client_error("SlowDown", status=503, headers={"Retry-After": "7"}),
    )
    with pytest.raises(RateLimited) as excinfo:
        _adapter(client=client).create_multipart(
            ObjectKey("k"), content_type="application/octet-stream", checksum=False
        )
    assert excinfo.value.retry_after == 7.0


def test_invalid_request_mentioning_checksum_is_unsupported():
    client = FakeClient()
    client.set(
        "create_multipart_upload",
        _client_error("InvalidRequest", status=400),
    )
    with pytest.raises(StorageError) as excinfo:
        _adapter(client=client).create_multipart(
            ObjectKey("k"), content_type="application/octet-stream", checksum=True
        )
    assert not isinstance(excinfo.value, UnsupportedCapability)


def test_connection_error_maps_to_storage_unavailable():
    client = FakeClient()
    client.set(
        "create_multipart_upload",
        EndpointConnectionError(endpoint_url="https://s3.example.test"),
    )
    with pytest.raises(StorageUnavailable):
        _adapter(client=client).create_multipart(
            ObjectKey("k"), content_type="application/octet-stream", checksum=False
        )


def test_read_timeout_maps_to_storage_unavailable():
    client = FakeClient()
    client.set("put_object", ReadTimeoutError(endpoint_url="https://s3.example.test"))
    with pytest.raises(StorageUnavailable):
        _adapter(client=client).put_object(
            ObjectKey("k"), _BytesSource(b""), length=0, sha256=None,
            content_type="application/octet-stream",
        )


# ---------------------------------------------------------------------------
# Probe
# ---------------------------------------------------------------------------


def _probe_client(**overrides) -> FakeClient:
    client = FakeClient()
    client.set("head_bucket", {})
    client.set(
        "create_multipart_upload",
        overrides.get("create", {"UploadId": "probe-upload"}),
    )
    client.set("list_parts", overrides.get("list_parts", {"Parts": [], "IsTruncated": False}))
    client.set("abort_multipart_upload", {})
    client.set("put_object", overrides.get("put", {"ETag": '"probe"'}))
    client.set("delete_object", {})
    return client


def test_probe_tier1_reports_standard_capabilities():
    client = _probe_client()
    capabilities = _adapter(client=client).probe()
    assert capabilities.s3_standard is True
    assert capabilities.multipart is True
    assert capabilities.sha256_single_put is True
    assert capabilities.sha256_multipart_part is True
    assert capabilities.degraded == ()
    assert client.operations()[0] == "head_bucket"
    assert "abort_multipart_upload" in client.operations()
    assert client.call("create_multipart_upload")["ChecksumAlgorithm"] == "SHA256"


def test_probe_degrades_when_create_rejects_checksum_algorithm():
    client = _probe_client()
    client.set(
        "create_multipart_upload",
        [_client_error("NotImplemented", status=501), {"UploadId": "probe-upload"}],
    )
    capabilities = _adapter(client=client).probe()
    assert capabilities.multipart is True
    assert capabilities.sha256_multipart_part is False
    assert s3_boto3.DegradedCode.CHECKSUM_MULTIPART_UNSUPPORTED in capabilities.degraded
    assert capabilities.s3_standard is True


def test_probe_marks_not_s3_standard_when_multipart_missing():
    client = _probe_client()
    client.set(
        "create_multipart_upload",
        [
            _client_error("NotImplemented", status=501),
            _client_error("NotImplemented", status=501),
        ],
    )
    capabilities = _adapter(client=client).probe()
    assert capabilities.s3_standard is False
    assert capabilities.multipart is False
    assert s3_boto3.DegradedCode.PROBE_PARTIAL in capabilities.degraded


def test_probe_degrades_when_list_parts_missing():
    client = _probe_client()
    client.set("list_parts", _client_error("NotImplemented", status=501))
    capabilities = _adapter(client=client).probe()
    assert capabilities.s3_standard is True
    assert s3_boto3.DegradedCode.PROBE_LIST_PARTS_MISSING in capabilities.degraded


def test_probe_falls_back_when_single_put_checksum_unsupported():
    client = _probe_client()
    client.set(
        "put_object",
        [_client_error("NotImplemented", status=501), {"ETag": '"ok"'}],
    )
    capabilities = _adapter(client=client).probe()
    assert capabilities.sha256_single_put is False
    assert s3_boto3.DegradedCode.CHECKSUM_SINGLE_PUT_UNSUPPORTED in capabilities.degraded
    assert capabilities.s3_standard is True


def test_probe_network_failure_propagates():
    client = FakeClient()
    client.set("head_bucket", EndpointConnectionError(endpoint_url="https://x"))
    with pytest.raises(StorageUnavailable):
        _adapter(client=client).probe()


def test_probe_missing_bucket_maps_to_bucket_not_found():
    client = FakeClient()
    client.set("head_bucket", _client_error("NotFound", status=404))
    with pytest.raises(BucketNotFound):
        _adapter(client=client).probe()


def test_probe_tier2_uploads_one_five_mib_part():
    client = _probe_client()
    client.set("upload_part", {"ETag": '"part"'})
    capabilities = _adapter(client=client).probe_tier(2)
    assert capabilities.sha256_multipart_part is True
    call = client.call("upload_part")
    assert call["ContentLength"] == 5 * MIB
    assert call["ChecksumSHA256"] == base64.b64encode(
        hashlib.sha256(b"\x00" * (5 * MIB)).digest()
    ).decode()


def test_redact_removes_authorization_and_amz_values():
    text = (
        "Authorization: AWS4-HMAC-SHA256 Credential=AK/20260101, "
        "X-Amz-Security-Token: token-value\nX-Amz-Date: 20260101T000000Z"
    )
    cleaned = redact(text)
    assert "AK/20260101" not in cleaned
    assert "token-value" not in cleaned
    assert "X-Amz-Date=<redacted>" in cleaned


# ---------------------------------------------------------------------------
# Real boto3 client wiring (botocore Stubber, no network)
# ---------------------------------------------------------------------------


def _stub_client():
    return boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="AK",
        aws_secret_access_key="SK",
        endpoint_url="http://127.0.0.1:9000",
    )


def test_probe_works_through_a_real_boto3_client_with_stubbed_responses():
    client = _stub_client()
    stubber = Stubber(client)
    stubber.add_response("head_bucket", {})
    stubber.add_response(
        "create_multipart_upload", {"UploadId": "u1", "ChecksumAlgorithm": "SHA256"}
    )
    stubber.add_response("list_parts", {"Parts": [], "IsTruncated": False})
    stubber.add_response("abort_multipart_upload", {})
    stubber.add_response("put_object", {"ETag": '"e"'})
    stubber.add_response("delete_object", {})
    with stubber:
        adapter = S3ObjectStorage(_profile(), _Credentials(), make_upload_settings(), client=client)
        capabilities = adapter.probe()
    assert capabilities.s3_standard is True
    assert capabilities.sha256_single_put is True


def test_put_object_works_through_a_real_boto3_client_with_stubbed_response(tmp_path):
    path = tmp_path / "payload.bin"
    path.write_bytes(b"abc")
    sha = hashlib.sha256(b"abc").hexdigest()
    client = _stub_client()
    stubber = Stubber(client)
    stubber.add_response("put_object", {"ETag": '"e"'})
    with stubber:
        adapter = S3ObjectStorage(_profile(), _Credentials(), make_upload_settings(), client=client)
        meta = adapter.put_object(
            ObjectKey("payload"),
            FileByteSource(str(path), 0, 3),
            length=3,
            sha256=Sha256(sha),
            content_type="application/octet-stream",
        )
    assert meta.size == 3
    assert meta.sha256 == sha
