"""Bucket Sync Publisher.

M0 skeleton: desktop shell, event bus, theme tokens and i18n only.
No database, no network, no business rules yet.

This package root deliberately imports nothing: importing ``bucket_publisher.domain``
must not pull PySide6/boto3 into ``sys.modules`` (see ``tests/test_layering.py``).
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
