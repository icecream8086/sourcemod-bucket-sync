"""Upload part planning (UPLOAD-PIPELINE section 3). Pure arithmetic.

The plan is content-independent: it decides *boundaries* (part number, offset,
length), never digests.  ``UploadEngine`` hashes each part exactly once during
the preprocessing pass and fills ``PlannedPart.sha256``; keeping hashing out of
``domain`` is what lets these rules stay a pure function.

Formulas, verbatim from UPLOAD-PIPELINE §3::

    MiB       = 1024 * 1024
    part_size = round_up_to_mib(max(cfg.part_size,
                                    ceil_div(size, 9000),
                                    5 * MiB))
    part_size = min(part_size, 5120 * MiB)        # S3 part ceiling (5 GiB)
    part_count = ceil_div(size, part_size)        # must be <= 10000

Other invariants from the same section, asserted by ``PartPlan``:

* part numbers start at 1 and are contiguous (no holes);
* ``sum(part.length) == size`` and offsets are continuous;
* ``size % part_size == 0`` does not append a zero-byte last part;
* a non-last part equals ``part_size`` and is >= 5 MiB; the last part may be
  smaller (including 5 MiB);
* ``size > 5 TiB`` is rejected (S3 object ceiling, §3's ``ENTITY_TOO_LARGE``);
* a single PUT plan (``size <= single_put_threshold``) has no parts and costs
  one Class A request.

Failure is reported through ``PartPlan.issues`` -- the function never raises
for user/config values.  Negative sizes are programmer errors and raise
``ValueError``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from .models import Severity, ValidationIssue
from .validation import make_issue

MIB = 1024 * 1024
GIB = 1024 * MIB
TIB = 1024 * GIB

MIN_PART_SIZE = 16 * MIB  # config.toml [upload].part_size lower bound
MAX_PART_SIZE = 5120 * MIB  # S3 single-part ceiling (5 GiB)
MIN_NONLAST_PART_SIZE = 5 * MIB  # S3 minimum for every part but the last
MAX_PARTS = 10000  # S3 CompleteMultipartUpload ceiling
PART_SIZE_HEADROOM = 9000  # §3: leave ~10% headroom below MAX_PARTS
MAX_OBJECT_SIZE = 5 * TIB  # S3 object ceiling
DEFAULT_SINGLE_PUT_THRESHOLD = 48 * MIB

PlanMode = Literal["single", "multipart"]


def ceil_div(numerator: int, denominator: int) -> int:
    """Integer ceiling division; ``denominator`` must be positive."""
    if denominator <= 0:
        raise ValueError("denominator must be positive")
    if numerator < 0:
        raise ValueError("numerator must be non-negative")
    return (numerator + denominator - 1) // denominator


def round_up_to_mib(value: int) -> int:
    """Round a byte count up to the next MiB boundary (0 stays 0)."""
    if value <= 0:
        return 0
    return ceil_div(value, MIB) * MIB


def part_size_for(size: int, configured_part_size: int) -> int:
    """The §3 formula result for ``size`` and a configured part size."""
    candidate = max(
        configured_part_size,
        ceil_div(size, PART_SIZE_HEADROOM),
        MIN_NONLAST_PART_SIZE,
    )
    return min(round_up_to_mib(candidate), MAX_PART_SIZE)


def estimated_class_a(mode: PlanMode, part_count: int) -> int:
    """S3 Class A request estimate: 1 for single PUT, ``n + 2`` for multipart.

    A resumed multipart adds one ``ListParts``, which the job (not the plan)
    accounts for.
    """
    if mode == "single":
        return 1
    return part_count + 2


@dataclass(frozen=True, slots=True)
class PlannedPart:
    """One part boundary.  ``sha256`` is filled by the preprocessing pass."""

    part_number: int
    offset: int
    length: int
    sha256: str | None = None


@dataclass(frozen=True, slots=True)
class PartPlan:
    """Immutable upload plan for one object (UPLOAD-PIPELINE §3).

    A single PUT plan has no parts and ``part_size == 0`` (the whole object is
    one request); a multipart plan has contiguous ``PlannedPart`` rows whose
    lengths sum to ``size``.
    """

    size: int
    mode: PlanMode
    part_size: int = 0
    parts: tuple[PlannedPart, ...] = ()
    estimated_class_a: int = 1
    issues: tuple[ValidationIssue, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        self._assert_invariants()

    def _assert_invariants(self) -> None:
        if self.size < 0:
            raise ValueError("PartPlan.size must be non-negative")
        if self.mode == "single":
            if self.parts:
                raise AssertionError("a single PUT plan must not contain parts")
            return
        if not self.parts:
            if not self._has_error:
                raise AssertionError("a multipart plan must contain at least one part")
            return
        offset = 0
        for index, part in enumerate(self.parts, start=1):
            if part.part_number != index:
                raise AssertionError("part numbers must start at 1 and be contiguous")
            if part.offset != offset:
                raise AssertionError("part offsets must be continuous")
            if part.length <= 0:
                raise AssertionError("every part must be non-empty")
            offset += part.length
        if offset != self.size:
            raise AssertionError("sum(part.length) must equal size")
        if len(self.parts) > 1:
            for part in self.parts[:-1]:
                if part.length != self.part_size:
                    raise AssertionError("every part but the last equals part_size")
                if part.length < MIN_NONLAST_PART_SIZE:
                    raise AssertionError("non-last parts must be at least 5 MiB")

    @property
    def _has_error(self) -> bool:
        return any(issue.severity is Severity.ERROR for issue in self.issues)

    @property
    def ok(self) -> bool:
        """True when the plan is actionable (no error issues)."""
        return not self._has_error

    @property
    def part_count(self) -> int:
        return len(self.parts)

    @property
    def total_bytes(self) -> int:
        return sum(part.length for part in self.parts)

    @property
    def is_multipart(self) -> bool:
        return self.mode == "multipart"


def plan_parts(size: int, part_size: int) -> tuple[PlannedPart, ...]:
    """Split ``[0, size)`` into contiguous parts of ``part_size`` bytes.

    Pure boundary math used by :func:`plan_for_size`; the S3 minimum-part rule
    is enforced by the resulting ``PartPlan`` (see ``__post_init__``).  A
    ``size`` that is an exact multiple of ``part_size`` produces no zero-byte
    last part; ``size == 0`` produces no parts at all.
    """
    if size < 0:
        raise ValueError("size must be non-negative")
    if part_size <= 0:
        raise ValueError("part_size must be positive")
    parts: list[PlannedPart] = []
    offset = 0
    part_number = 1
    while offset < size:
        length = min(part_size, size - offset)
        parts.append(PlannedPart(part_number=part_number, offset=offset, length=length))
        offset += length
        part_number += 1
    return tuple(parts)


def _failed(size: int, mode: PlanMode, issue: ValidationIssue) -> PartPlan:
    return PartPlan(size=size, mode=mode, part_size=0, parts=(), issues=(issue,))


def plan_for_size(
    size: int,
    part_size: int,
    single_put_threshold: int = DEFAULT_SINGLE_PUT_THRESHOLD,
) -> PartPlan:
    """Build a ``PartPlan`` for a local file of ``size`` bytes.

    ``part_size`` is ``[upload].part_size`` from ``config.toml`` (validated
    here only when a multipart plan is actually needed; a single PUT ignores
    it).  ``single_put_threshold`` outside its configured range is clamped --
    ``ConfigStore`` owns that range check, this function only plans.
    """
    if size < 0:
        raise ValueError("size must be non-negative")
    single_limit = min(max(int(single_put_threshold), 0), MAX_PART_SIZE)
    mode: PlanMode = "single" if size <= single_limit else "multipart"
    if size > MAX_OBJECT_SIZE:
        return _failed(
            size,
            "multipart",
            make_issue(
                "UPLOAD_ENTITY_TOO_LARGE",
                params={"size": size, "limit": MAX_OBJECT_SIZE},
            ),
        )
    if mode == "single":
        return PartPlan(
            size=size,
            mode="single",
            part_size=0,
            parts=(),
            estimated_class_a=estimated_class_a("single", 0),
        )
    if not (MIN_PART_SIZE <= part_size <= MAX_PART_SIZE):
        return _failed(
            size,
            "multipart",
            make_issue(
                "PART_SIZE_OUT_OF_RANGE",
                field="part_size",
                params={
                    "value": part_size,
                    "min": MIN_PART_SIZE,
                    "max": MAX_PART_SIZE,
                },
            ),
        )
    effective_part_size = part_size_for(size, part_size)
    part_count = ceil_div(size, effective_part_size)
    if part_count > MAX_PARTS:
        return _failed(
            size,
            "multipart",
            make_issue(
                "UPLOAD_PART_COUNT_OVERFLOW",
                params={
                    "size": size,
                    "part_size": effective_part_size,
                    "max_parts": MAX_PARTS,
                },
            ),
        )
    parts = plan_parts(size, effective_part_size)
    return PartPlan(
        size=size,
        mode="multipart",
        part_size=effective_part_size,
        parts=parts,
        estimated_class_a=estimated_class_a("multipart", len(parts)),
    )


__all__ = [
    "DEFAULT_SINGLE_PUT_THRESHOLD",
    "GIB",
    "MAX_OBJECT_SIZE",
    "MAX_PARTS",
    "MAX_PART_SIZE",
    "MIB",
    "MIN_NONLAST_PART_SIZE",
    "MIN_PART_SIZE",
    "PART_SIZE_HEADROOM",
    "PartPlan",
    "PlanMode",
    "PlannedPart",
    "TIB",
    "ceil_div",
    "estimated_class_a",
    "part_size_for",
    "plan_for_size",
    "plan_parts",
    "round_up_to_mib",
]
