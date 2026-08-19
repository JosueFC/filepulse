"""Unit tests for app.core.drift.volume_drift.

Uses small, hand-built ProfileReport fixtures — this module only compares
row_count, already computed by the profiler.
"""

import pytest

from app.core.drift.volume_drift import (
    DEFAULT_THRESHOLD,
    VolumeDriftError,
    detect_volume_drift,
)
from app.core.profiler import ProfileReport


def make_report(row_count: int) -> ProfileReport:
    return ProfileReport(
        row_count=row_count,
        column_count=1,
        columns=(),
        metric_summaries=(),
        primary_key_duplicate_group_count=0,
        primary_key_duplicate_row_count=0,
        date_min=None,
        date_max=None,
        date_unparseable_count=0,
        sql_statements={},
    )


def test_no_drift_when_row_count_is_identical():
    result = detect_volume_drift(make_report(1000), make_report(1000), threshold=0.10)

    assert result.percent_change == pytest.approx(0.0)
    assert result.has_drift is False


def test_increase_past_threshold_is_flagged():
    result = detect_volume_drift(make_report(1000), make_report(1500), threshold=0.10)

    assert result.percent_change == pytest.approx(0.5)
    assert result.has_drift is True


def test_decrease_past_threshold_is_also_flagged():
    """Both directions are flagged — a sudden row-count drop (broken
    upstream filter, partial data loss) is just as worth catching as a
    spike."""
    result = detect_volume_drift(make_report(1000), make_report(500), threshold=0.10)

    assert result.percent_change == pytest.approx(-0.5)
    assert result.has_drift is True


def test_change_within_threshold_is_not_flagged():
    result = detect_volume_drift(make_report(1000), make_report(1050), threshold=0.10)

    assert result.percent_change == pytest.approx(0.05)
    assert result.has_drift is False


# --- Explicit boundary cases -----------------------------------------------


def test_increase_exactly_at_threshold_is_not_flagged():
    """The threshold itself is inclusive of "not flagged" — a percent
    change exactly equal to the threshold does not exceed it. Mirrors
    null_drift's own boundary convention."""
    result = detect_volume_drift(make_report(1000), make_report(1100), threshold=0.10)

    assert result.percent_change == pytest.approx(0.10)
    assert result.has_drift is False


def test_increase_just_over_threshold_is_flagged():
    result = detect_volume_drift(make_report(1000), make_report(1101), threshold=0.10)

    assert result.percent_change == pytest.approx(0.101)
    assert result.has_drift is True


def test_decrease_exactly_at_threshold_is_not_flagged():
    result = detect_volume_drift(make_report(1000), make_report(900), threshold=0.10)

    assert result.percent_change == pytest.approx(-0.10)
    assert result.has_drift is False


def test_decrease_just_over_threshold_is_flagged():
    result = detect_volume_drift(make_report(1000), make_report(899), threshold=0.10)

    assert result.percent_change == pytest.approx(-0.101)
    assert result.has_drift is True


def test_zero_threshold_flags_any_nonzero_change():
    result = detect_volume_drift(make_report(1000), make_report(1001), threshold=0.0)

    assert result.has_drift is True


# --- Zero-baseline edge case ------------------------------------------------


def test_baseline_zero_and_current_zero_is_not_flagged():
    result = detect_volume_drift(make_report(0), make_report(0), threshold=0.10)

    assert result.percent_change == pytest.approx(0.0)
    assert result.has_drift is False


def test_baseline_zero_and_current_nonzero_is_always_flagged():
    """Going from zero rows to any rows has no finite percentage — treated
    as an infinite increase, which any finite threshold will flag."""
    result = detect_volume_drift(make_report(0), make_report(1), threshold=1000.0)

    assert result.percent_change == float("inf")
    assert result.has_drift is True


# --- Defaults / validation --------------------------------------------------


def test_default_threshold_is_used_when_not_specified():
    result = detect_volume_drift(make_report(1000), make_report(1200))

    assert result.threshold == DEFAULT_THRESHOLD
    assert result.has_drift is True  # 20% change > default 10%


def test_negative_threshold_raises_clear_error():
    with pytest.raises(VolumeDriftError, match="not be negative"):
        detect_volume_drift(make_report(100), make_report(100), threshold=-0.1)


def test_large_threshold_above_one_is_allowed():
    """Unlike null_drift's bounded [0, 1] rate threshold, volume percent
    change is unbounded above (row count can more than double), so a
    threshold greater than 1.0 is perfectly valid."""
    result = detect_volume_drift(make_report(1000), make_report(3000), threshold=1.5)

    assert result.percent_change == pytest.approx(2.0)
    assert result.has_drift is True
