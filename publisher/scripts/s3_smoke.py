"""Real S3-compatible smoke test (RustFS / MinIO / Cloudflare R2).

This is the test that the unit suite cannot be: it speaks the real S3 protocol
with the real boto3 adapter. Credentials are **only** read from the environment
and are never written to the repo or printed.

    # PowerShell
    $env:BSP_S3_ENDPOINT="https://<account>.r2.cloudflarestorage.com"
    $env:BSP_S3_BUCKET="<bucket>"
    $env:BSP_S3_ACCESS_KEY="..."
    $env:BSP_S3_SECRET_KEY="..."
    $env:BSP_S3_REGION="auto"
    .venv\\Scripts\\python.exe scripts\\s3_smoke.py

Optional: ``BSP_S3_PATH_STYLE=1`` (default), ``BSP_S3_PREFIX=_smoke/``,
``BSP_S3_KEEP=1`` to keep the objects for inspection.

Checks: probe, single PUT + HEAD, multipart create/part/list/complete + HEAD,
and (when the endpoint supports it) a real ``UploadEngine`` publish of one
single-PUT entry and one multipart entry through the workspace catalog.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from botocore.config import Config

from bucket_publisher.application.catalog_service import CatalogService
from bucket_publisher.application.entry_service import EntryService
from bucket_publisher.application.publish_service import PublishService
from bucket_publisher.application.upload_engine import FileByteSource, UploadEngine
from bucket_publisher.infrastructure.catalog import open_catalog
from bucket_publisher.infrastructure.clock import SystemClock
from bucket_publisher.infrastructure.config import TomlConfigStore
from bucket_publisher.infrastructure.events.inproc_bus import InprocEventBus
from bucket_publisher.domain.models import BucketProfile
from bucket_publisher.infrastructure.storage import S3ObjectStorage
from bucket_publisher.ports.object_storage import ObjectKey, Sha256, UnsupportedCapability
from bucket_publisher.ports.settings import UploadSettings

MIB = 1024 * 1024


class _EnvCredentials:
    source = "environment"

    def __init__(self) -> None:
        self.access_key = os.environ["BSP_S3_ACCESS_KEY"]
        self.secret_key = os.environ["BSP_S3_SECRET_KEY"]
        self.session_token = os.environ.get("BSP_S3_SESSION_TOKEN") or None


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _client(profile: BucketProfile):
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=profile.endpoint,
        region_name=profile.region,
        aws_access_key_id=os.environ["BSP_S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["BSP_S3_SECRET_KEY"],
        aws_session_token=os.environ.get("BSP_S3_SESSION_TOKEN") or None,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path" if profile.path_style else "auto"},
        ),
    )


def _redacted_meta(meta) -> dict[str, Any]:
    return {
        "key": str(meta.key),
        "size": int(meta.size),
        "etag": bool(meta.etag),
        "sha256": (meta.sha256[:8] + "…") if meta.sha256 else None,
        "checksum_level": str(meta.checksum_level),
        "last_modified": meta.last_modified.isoformat() if meta.last_modified else None,
    }


def main() -> int:
    required = ("BSP_S3_ENDPOINT", "BSP_S3_BUCKET", "BSP_S3_ACCESS_KEY", "BSP_S3_SECRET_KEY")
    missing = [name for name in required if not os.environ.get(name)]
    if missing:
        print(f"missing env: {', '.join(missing)}")
        return 2

    endpoint = os.environ["BSP_S3_ENDPOINT"].rstrip("/")
    bucket = os.environ["BSP_S3_BUCKET"]
    region = os.environ.get("BSP_S3_REGION", "auto")
    path_style = os.environ.get("BSP_S3_PATH_STYLE", "1") not in {"0", "false", "no"}
    prefix = os.environ.get("BSP_S3_PREFIX", "_bsp_smoke/")
    keep = os.environ.get("BSP_S3_KEEP", "").lower() in {"1", "true", "yes"}

    profile = BucketProfile(
        name="smoke",
        endpoint=endpoint,
        bucket=bucket,
        region=region,
        path_style=path_style,
    )
    settings = UploadSettings(
        single_put_threshold=1 * MIB,
        part_size=16 * MIB,
        max_parts_in_flight=2,
        max_concurrent_jobs=1,
    )
    storage = S3ObjectStorage(profile, _EnvCredentials(), settings)
    report: dict[str, Any] = {
        "endpoint_host": endpoint.split("://", 1)[-1].split("/", 1)[0],
        "bucket": bucket,
        "region": region,
        "path_style": path_style,
        "checks": {},
    }
    keys: list[str] = []
    client = _client(profile)

    def check(name: str, fn) -> dict[str, Any] | None:
        try:
            detail = fn()
            report["checks"][name] = {"ok": True, "detail": detail}
            print(f"PASS {name}")
            return detail
        except Exception as exc:  # noqa: BLE001 - report the real failure
            report["checks"][name] = {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
            return None

    def probe() -> dict[str, Any]:
        caps = storage.probe()
        return {
            "s3_standard": caps.s3_standard,
            "multipart": caps.multipart,
            "sha256_single_put": caps.sha256_single_put,
            "sha256_multipart_part": caps.sha256_multipart_part,
            "degraded": [str(code) for code in caps.degraded],
        }

    check("probe", probe)

    def single_put() -> dict[str, Any]:
        data = b"bsp smoke single put\n" * 128
        key = f"{prefix}single-{datetime.now(timezone.utc).timestamp():.0f}.bin"
        # use the real constructor via a temp file, matching production paths
        fd, name = tempfile.mkstemp(prefix="bsp-s3-")
        os.close(fd)
        path = Path(name)
        path.write_bytes(data)
        try:
            source = FileByteSource(str(path), 0, len(data))
            meta = storage.put_object(
                ObjectKey(key),
                source,
                length=len(data),
                sha256=Sha256(_sha(data)),
                content_type="application/octet-stream",
            )
            keys.append(key)
            head = storage.head_or_none(ObjectKey(key))
            return {
                "meta": _redacted_meta(meta),
                "head_size": int(head.size) if head else None,
            }
        finally:
            path.unlink(missing_ok=True)

    check("single_put_head", single_put)

    def multipart() -> dict[str, Any]:
        part_size = 5 * MIB
        data = os.urandom(part_size + 1 * MIB)
        key = f"{prefix}multipart-{datetime.now(timezone.utc).timestamp():.0f}.bin"
        fd, name = tempfile.mkstemp(prefix="bsp-s3-")
        os.close(fd)
        path = Path(name)
        path.write_bytes(data)
        upload_id = None
        try:
            try:
                upload_id = storage.create_multipart(
                    ObjectKey(key), content_type="application/octet-stream", checksum=True
                )
            except Exception:
                upload_id = storage.create_multipart(
                    ObjectKey(key), content_type="application/octet-stream", checksum=False
                )
            def upload_parts(use_checksum: bool):
                return (
                    storage.upload_part(
                        ObjectKey(key),
                        upload_id,
                        1,
                        FileByteSource(str(path), 0, part_size),
                        length=part_size,
                        sha256=Sha256(_sha(data[:part_size])) if use_checksum else None,
                    ),
                    storage.upload_part(
                        ObjectKey(key),
                        upload_id,
                        2,
                        FileByteSource(str(path), part_size, len(data) - part_size),
                        length=len(data) - part_size,
                        sha256=Sha256(_sha(data[part_size:])) if use_checksum else None,
                    ),
                )

            try:
                part1, part2 = upload_parts(True)
            except UnsupportedCapability:
                # Some backends accept the multipart checksum algorithm but
                # reject per-part checksum headers (observed on R2). Degrade
                # exactly like UploadEngine does: abort and restart without it.
                storage.abort(ObjectKey(key), upload_id)
                upload_id = storage.create_multipart(
                    ObjectKey(key), content_type="application/octet-stream", checksum=False
                )
                part1, part2 = upload_parts(False)
            page = storage.list_parts(ObjectKey(key), upload_id)
            meta = storage.complete(ObjectKey(key), upload_id, [part1, part2])
            keys.append(key)
            head = storage.head_or_none(ObjectKey(key))
            return {
                "upload_id": upload_id[:8] + "…",
                "parts_seen": len(page.parts),
                "meta": _redacted_meta(meta),
                "head_size": int(head.size) if head else None,
                "checksum_parts": [bool(part1.checksum_sha256), bool(part2.checksum_sha256)],
            }
        except Exception:
            if upload_id:
                try:
                    storage.abort(ObjectKey(key), upload_id)
                except Exception:  # noqa: BLE001 - best effort
                    pass
            raise
        finally:
            path.unlink(missing_ok=True)

    check("multipart_resume_list_complete", multipart)

    def engine_publish() -> dict[str, Any]:
        """Real UploadEngine + PublishService against the live bucket."""
        work = Path(tempfile.mkdtemp(prefix="bsp-s3-ws-"))
        single = work / "single.bin"
        multi = work / "multipart.bin"
        single.write_bytes(b"engine single put\n" * 200)
        multi.write_bytes(os.urandom(6 * MIB))
        (work / "config.toml").write_text(
            "[workspace]\nactive_profile_id = 0\n"
            "[upload]\nsingle_put_threshold = 1048576\npart_size = 16777216\n",
            encoding="utf-8",
        )
        store = open_catalog(work / "workspace.sqlite")
        config = TomlConfigStore(work / "config.toml")
        bus = InprocEventBus()
        clock = SystemClock()
        catalog = CatalogService(store, config, bus, clock)
        entries = EntryService(store, bus, clock)
        profile = catalog.create_profile(
            "smoke", endpoint, bucket, region, path_style=path_style
        )
        assert profile.id is not None
        catalog.set_active_profile(profile.id)
        keys = []
        for path, label in ((single, "single"), (multi, "multipart")):
            key = f"{prefix}engine-{label}-{datetime.now(timezone.utc).timestamp():.0f}.bin"
            data = path.read_bytes()
            entries.create_entry(
                profile.id,
                key,
                sha256=Sha256(_sha(data)),
                size=len(data),
                local_path=str(path),
                sync=True,
            )
            keys.append(key)
        engine = UploadEngine(
            storage=S3ObjectStorage(profile, _EnvCredentials(), config.load().upload),
            catalog=store,
            clock=clock,
            config=config,
            bus=bus,
        )
        service = PublishService(
            catalog=store, config=config, clock=clock, engine=engine, bus=bus
        )
        result = service.start(profile.id)
        uploaded = {
            str(entry.key): str(entry.status)
            for entry in entries.list_entries(profile.id)
        }
        store.close()
        shutil.rmtree(work, ignore_errors=True)
        return {
            "jobs": [
                {"key": job.key, "state": str(job.state)} for job in result.jobs
            ],
            "entries": uploaded,
            "keys": keys,
        }

    engine_result = check("engine_publish_single_and_multipart", engine_publish)
    if engine_result:
        keys.extend(engine_result.get("keys", ()))
        report["checks"]["engine_publish_single_and_multipart"]["detail"].pop("keys", None)

    if not keep:
        for key in dict.fromkeys(keys):
            try:
                client.delete_object(Bucket=bucket, Key=key)
            except Exception:  # noqa: BLE001 - cleanup is diagnostic only
                pass
        report["cleanup"] = len(dict.fromkeys(keys))
    else:
        report["kept_keys"] = keys

    print(json.dumps(report, ensure_ascii=False, indent=2))
    failed = [name for name, result in report["checks"].items() if not result["ok"]]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
