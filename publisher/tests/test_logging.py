"""Logging pipeline: one UTF-8 text file, console opt-in, and redaction.

The database is scanned too: no log line, ``ERROR`` marker or traceback text may
ever appear in a workspace cell (logs never enter SQLite).
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bucket_publisher.domain.models import BucketProfile, MapEntry
from bucket_publisher.infrastructure.catalog import SqliteCatalog, TABLE_NAMES
from bucket_publisher.infrastructure.logging import (
    RedactFilter,
    configure,
    redact,
    reset,
)

SECRET = "super-secret-token-value"
MARKER = "marker-9b1d"


def managed_handlers() -> list[logging.Handler]:
    return [
        handler
        for handler in logging.getLogger().handlers
        if getattr(handler, "_bsp_managed", False)
    ]


def flush_handlers() -> None:
    for handler in logging.getLogger().handlers:
        handler.flush()


@pytest.fixture(autouse=True)
def clean_logging() -> None:
    yield
    reset()
    logging.getLogger().setLevel(logging.WARNING)


# --------------------------------------------------------------------------- #
# file + console handlers
# --------------------------------------------------------------------------- #
def test_file_handler_receives_records_and_redacts(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "publisher.log"
    configure("INFO", log_file, console=False)
    logger = logging.getLogger("bucket_publisher.test")
    logger.info("export job-1 Authorization: Bearer %s", SECRET)
    logger.warning("X-Amz-Security-Token: %s", "token-value-123")
    flush_handlers()

    assert log_file.exists()
    text = log_file.read_text(encoding="utf-8")
    assert "job-1" in text
    assert "Authorization: ***" in text
    assert SECRET not in text
    assert "token-value-123" not in text
    assert not any(
        getattr(handler, "_bsp_console", False) for handler in managed_handlers()
    )


def test_console_handler_only_when_requested(tmp_path: Path) -> None:
    log_file = tmp_path / "publisher.log"
    configure("INFO", log_file, console=False)
    assert len(managed_handlers()) == 1

    configure("INFO", log_file, console=True)
    handlers = managed_handlers()
    assert len(handlers) == 2
    assert (
        sum(getattr(handler, "_bsp_console", False) for handler in handlers) == 1
    )

    # Re-configuring replaces handlers instead of stacking them.
    configure("INFO", log_file, console=True)
    assert len(managed_handlers()) == 2


def test_configure_is_idempotent_for_output_lines(tmp_path: Path) -> None:
    log_file = tmp_path / "publisher.log"
    configure("INFO", log_file)
    configure("INFO", log_file)
    logging.getLogger("bucket_publisher.test").info("one-line %s", MARKER)
    flush_handlers()
    text = log_file.read_text(encoding="utf-8")
    assert text.count(MARKER) == 1


def test_level_filters_lower_severity(tmp_path: Path) -> None:
    log_file = tmp_path / "publisher.log"
    configure("WARNING", log_file)
    logger = logging.getLogger("bucket_publisher.test")
    logger.info("dropped-record")
    logger.warning("kept-record")
    flush_handlers()
    text = log_file.read_text(encoding="utf-8")
    assert "kept-record" in text
    assert "dropped-record" not in text
    assert logging.getLogger().level == logging.WARNING


# --------------------------------------------------------------------------- #
# redaction
# --------------------------------------------------------------------------- #
def test_redact_covers_headers_queries_and_generic_secrets() -> None:
    samples = [
        f"Authorization: Bearer {SECRET}",
        "X-Amz-Security-Token: aws-token-abc",
        "GET /?X-Amz-Signature=deadbeef&X-Amz-Credential=AKIA123",
        "password=hunter2",
        b"Authorization: Bearer bytes-secret",
    ]
    for sample in samples:
        cleaned = redact(sample)
        assert "***" in cleaned
        assert redact(cleaned) == cleaned  # idempotent
    assert SECRET not in redact(samples[0])
    assert "aws-token-abc" not in redact(samples[1])
    assert "deadbeef" not in redact(samples[2])
    assert "AKIA123" not in redact(samples[2])
    assert "hunter2" not in redact(samples[3])
    assert "bytes-secret" not in redact(samples[4])
    assert redact(None) == ""


def test_redact_filter_rewrites_the_record_message() -> None:
    record = logging.LogRecord(
        name="bucket_publisher.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Authorization: Bearer %s",
        args=(SECRET,),
        exc_info=None,
    )
    assert RedactFilter().filter(record) is True
    assert SECRET not in record.getMessage()
    assert "***" in record.getMessage()


# --------------------------------------------------------------------------- #
# the catalog never stores log text
# --------------------------------------------------------------------------- #
def test_database_never_contains_log_text_or_error_markers(tmp_path: Path) -> None:
    db_path = tmp_path / "workspace.sqlite"
    catalog = SqliteCatalog(db_path)
    try:
        now = datetime.now(timezone.utc)
        catalog.write(
            lambda session: session.profiles.insert(
                BucketProfile(
                    name="main",
                    endpoint="http://127.0.0.1:9000",
                    region="us-east-1",
                    bucket="bucket-a",
                ),
                now=now,
            )
        )
        catalog.write(
            lambda session: session.entries.insert(
                MapEntry(profile_id=1, key="maps/a.vpk"), now=now
            )
        )
    finally:
        catalog.close()

    log_file = tmp_path / "logs" / "publisher.log"
    configure("DEBUG", log_file)
    logging.getLogger("bucket_publisher.catalog").info(
        "export summary %s Authorization: Bearer %s", MARKER, SECRET
    )
    flush_handlers()
    assert MARKER in log_file.read_text(encoding="utf-8")

    conn = sqlite3.connect(db_path)
    try:
        tables = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        assert sorted(tables) == sorted(TABLE_NAMES)
        cells: list[str] = []
        for table in tables:
            for row in conn.execute(f'SELECT * FROM "{table}"').fetchall():
                cells.extend(str(value) for value in row)
    finally:
        conn.close()

    haystack = "\n".join(cells)
    assert "ERROR" not in haystack
    assert "Traceback" not in haystack
    assert MARKER not in haystack
    assert SECRET not in haystack
    assert "Authorization" not in haystack
    for table in tables:
        assert "log" not in table
        assert "settings" not in table
        assert "plugin" not in table
