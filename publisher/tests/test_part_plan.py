"""Tests for ``domain.part_plan`` (UPLOAD-PIPELINE section 3)."""

from __future__ import annotations

import pytest

from bucket_publisher.domain import part_plan
from bucket_publisher.domain.models import Severity
from bucket_publisher.domain.part_plan import (
    DEFAULT_SINGLE_PUT_THRESHOLD,
    MAX_OBJECT_SIZE,
    MAX_PARTS,
    MAX_PART_SIZE,
    MIB,
    MIN_NONLAST_PART_SIZE,
    MIN_PART_SIZE,
    PART_SIZE_HEADROOM,
    PartPlan,
    PlannedPart,
    ceil_div,
    estimated_class_a,
    part_size_for,
    plan_for_size,
    plan_parts,
    round_up_to_mib,
)


def codes(issues) -> list[str]:
    return [issue.code for issue in issues]


def only(issues, code: str):
    matches = [issue for issue in issues if issue.code == code]
    assert len(matches) == 1, f"expected one {code} in {codes(issues)}"
    return matches[0]


# --- arithmetic helpers -----------------------------------------------------


def test_ceil_div() -> None:
    assert ceil_div(0, 10) == 0
    assert ceil_div(1, 10) == 1
    assert ceil_div(10, 10) == 1
    assert ceil_div(11, 10) == 2
    with pytest.raises(ValueError):
        ceil_div(1, 0)
    with pytest.raises(ValueError):
        ceil_div(-1, 10)


def test_round_up_to_mib() -> None:
    assert round_up_to_mib(0) == 0
    assert round_up_to_mib(1) == MIB
    assert round_up_to_mib(MIB) == MIB
    assert round_up_to_mib(MIB + 1) == 2 * MIB
    assert round_up_to_mib(MIB * 3) == 3 * MIB


# --- part_size formula ------------------------------------------------------


def test_part_size_uses_configured_value_when_dominant() -> None:
    assert part_size_for(1 * MIB, 48 * MIB) == 48 * MIB
    assert part_size_for(1 * MIB, 16 * MIB) == 16 * MIB


def test_part_size_has_9000_headroom() -> None:
    size = 9000 * 3 * MIB
    # ceil_div(size, 9000) == 3 MiB but the 5 MiB floor wins.
    assert part_size_for(size, 1 * MIB) == MIN_NONLAST_PART_SIZE
    size = 9000 * 7 * MIB
    assert part_size_for(size, 1 * MIB) == 7 * MIB
    assert PART_SIZE_HEADROOM == 9000


def test_part_size_is_rounded_up_to_mib() -> None:
    size = 9000 * (5 * MIB + 1)
    assert part_size_for(size, 1 * MIB) == 6 * MIB


def test_part_size_is_capped_at_5_gib() -> None:
    assert part_size_for(MAX_OBJECT_SIZE, 6 * 1024 * MIB) == MAX_PART_SIZE


def test_part_size_for_5_tib_under_headroom() -> None:
    size = MAX_OBJECT_SIZE
    part_size = part_size_for(size, 48 * MIB)
    assert part_size % MIB == 0
    assert part_size == 583 * MIB
    assert ceil_div(size, part_size) <= MAX_PARTS


# --- plan shapes ------------------------------------------------------------


def test_zero_byte_file_is_single_put() -> None:
    plan = plan_for_size(0, 48 * MIB)
    assert plan.ok is True
    assert plan.mode == "single"
    assert plan.parts == ()
    assert plan.part_count == 0
    assert plan.total_bytes == 0
    assert plan.estimated_class_a == 1
    assert plan.is_multipart is False


def test_threshold_boundary() -> None:
    threshold = DEFAULT_SINGLE_PUT_THRESHOLD
    assert plan_for_size(threshold, 48 * MIB).mode == "single"
    assert plan_for_size(threshold + 1, 48 * MIB).mode == "multipart"


def test_single_put_ignores_part_size() -> None:
    # A single PUT does not partition, so an unusable part size is irrelevant.
    plan = plan_for_size(10 * MIB, 1, single_put_threshold=48 * MIB)
    assert plan.ok is True
    assert plan.mode == "single"


def test_multipart_plan_shape_and_invariants() -> None:
    size = 100 * MIB
    plan = plan_for_size(size, 48 * MIB)
    assert plan.ok is True
    assert plan.mode == "multipart"
    assert plan.part_size == 48 * MIB
    assert plan.part_count == 3
    assert [p.length for p in plan.parts] == [48 * MIB, 48 * MIB, 4 * MIB]
    assert [p.part_number for p in plan.parts] == [1, 2, 3]
    assert [p.offset for p in plan.parts] == [0, 48 * MIB, 96 * MIB]
    assert plan.total_bytes == size
    assert plan.estimated_class_a == plan.part_count + 2


def test_no_zero_byte_last_part_on_exact_multiple() -> None:
    size = 96 * MIB
    plan = plan_for_size(size, 48 * MIB)
    assert [p.length for p in plan.parts] == [48 * MIB, 48 * MIB]
    assert plan.total_bytes == size


def test_last_part_may_be_small_but_non_last_may_not() -> None:
    size = 97 * MIB
    plan = plan_for_size(size, 48 * MIB)
    assert plan.parts[-1].length == 1 * MIB
    assert plan.parts[-1].length < MIN_NONLAST_PART_SIZE
    for part in plan.parts[:-1]:
        assert part.length >= MIN_NONLAST_PART_SIZE


def test_plan_for_random_sizes_keeps_invariants() -> None:
    for size in (48 * MIB + 1, 200 * MIB + 12345, 3 * 1024 * MIB + 7):
        plan = plan_for_size(size, 48 * MIB)
        parts = plan.parts
        assert sum(part.length for part in parts) == size
        assert [part.part_number for part in parts] == list(range(1, len(parts) + 1))
        offset = 0
        for part in parts:
            assert part.offset == offset
            offset += part.length
        for part in parts[:-1]:
            assert part.length == plan.part_size
        assert all(part.length > 0 for part in parts)
        assert plan.part_size % MIB == 0


def test_estimated_class_a_helper() -> None:
    assert estimated_class_a("single", 0) == 1
    assert estimated_class_a("multipart", 4) == 6


# --- failures ---------------------------------------------------------------


def test_size_over_5_tib_rejected() -> None:
    plan = plan_for_size(MAX_OBJECT_SIZE + 1, 48 * MIB)
    assert plan.ok is False
    issue = only(plan.issues, "UPLOAD_ENTITY_TOO_LARGE")
    assert issue.severity is Severity.ERROR
    assert issue.params == {"size": MAX_OBJECT_SIZE + 1, "limit": MAX_OBJECT_SIZE}


def test_part_size_below_config_minimum() -> None:
    plan = plan_for_size(100 * MIB, MIN_PART_SIZE - 1)
    assert plan.ok is False
    issue = only(plan.issues, "PART_SIZE_OUT_OF_RANGE")
    assert issue.params == {
        "value": MIN_PART_SIZE - 1,
        "min": MIN_PART_SIZE,
        "max": MAX_PART_SIZE,
    }


def test_part_size_above_config_maximum() -> None:
    plan = plan_for_size(6 * 1024 * MIB, MAX_PART_SIZE + 1)
    assert "PART_SIZE_OUT_OF_RANGE" in codes(plan.issues)


def test_part_count_overflow(monkeypatch) -> None:
    monkeypatch.setattr(part_plan, "MAX_PARTS", 10)
    plan = plan_for_size(600 * MIB, 48 * MIB)
    assert plan.ok is False
    issue = only(plan.issues, "UPLOAD_PART_COUNT_OVERFLOW")
    assert issue.params["size"] == 600 * MIB
    assert issue.params["part_size"] == 48 * MIB
    assert issue.params["max_parts"] == 10


def test_negative_size_is_a_programmer_error() -> None:
    with pytest.raises(ValueError):
        plan_for_size(-1, 48 * MIB)


# --- direct helpers ---------------------------------------------------------


def test_plan_parts_zero_and_bad_arguments() -> None:
    assert plan_parts(0, 48 * MIB) == ()
    with pytest.raises(ValueError):
        plan_parts(-1, 48 * MIB)
    with pytest.raises(ValueError):
        plan_parts(1, 0)


def test_plan_parts_direct() -> None:
    parts = plan_parts(10, 4)
    assert [part.length for part in parts] == [4, 4, 2]
    assert [part.offset for part in parts] == [0, 4, 8]


def test_part_plan_constructor_asserts_invariants() -> None:
    with pytest.raises(AssertionError):
        PartPlan(
            size=10,
            mode="multipart",
            part_size=4,
            parts=(PlannedPart(1, 0, 4), PlannedPart(3, 4, 6)),
        )
    with pytest.raises(AssertionError):
        PartPlan(
            size=10,
            mode="multipart",
            part_size=4,
            parts=(PlannedPart(1, 0, 4), PlannedPart(2, 5, 5)),
        )
    with pytest.raises(AssertionError):
        PartPlan(size=10, mode="multipart", part_size=4, parts=())
    with pytest.raises(AssertionError):
        PartPlan(
            size=10,
            mode="single",
            part_size=0,
            parts=(PlannedPart(1, 0, 10),),
        )
    with pytest.raises(AssertionError):
        # Non-last parts below the S3 5 MiB floor.
        PartPlan(
            size=2 * MIB,
            mode="multipart",
            part_size=1 * MIB,
            parts=(PlannedPart(1, 0, 1 * MIB), PlannedPart(2, 1 * MIB, 1 * MIB)),
        )


def test_planned_part_digest_is_filled_later() -> None:
    part = PlannedPart(1, 0, 4)
    assert part.sha256 is None
    filled = PlannedPart(1, 0, 4, sha256="0" * 64)
    assert filled.sha256 == "0" * 64
