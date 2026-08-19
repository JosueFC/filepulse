"""Unit tests for app.core.drift.null_drift.

Uses small, hand-built ProfileReport/ColumnProfile fixtures — this module
only compares null_rate values already computed by the profiler, so
there's no need to run DuckDB or build a real DataFrame.
"""

import pytest

from app.core.drift.null_drift import (
    DEFAULT_THRESHOLD,
    NullDriftError,
    NullRateChange,
    detect_null_rate_drift,
)
from app.core.profiler import ColumnProfile, ProfileReport


def make_column(name: str, null_rate: float):
    return ColumnProfile(
        name=name, null_count=0, null_rate=null_rate, distinct_count=1, inferred_type="string"
    )


def make_report(columns: list[ColumnProfile]) -> ProfileReport:
    return ProfileReport(
        row_count=100,
        column_count=len(columns),
        columns=tuple(columns),
        metric_summaries=(),
        primary_key_duplicate_group_count=0,
        primary_key_duplicate_row_count=0,
        date_min=None,
        date_max=None,
        date_unparseable_count=0,
        sql_statements={},
    )


def test_no_drift_when_null_rates_are_identical():
    baseline = make_report([make_column("region", 0.10), make_column("email", 0.02)])
    current = make_report([make_column("region", 0.10), make_column("email", 0.02)])

    result = detect_null_rate_drift(baseline, current, threshold=0.05)

    assert result.changes == ()
    assert result.has_drift is False


def test_null_rate_increase_past_threshold_is_flagged():
    baseline = make_report([make_column("region", 0.05)])
    current = make_report([make_column("region", 0.25)])  # +0.20, threshold 0.10

    result = detect_null_rate_drift(baseline, current, threshold=0.10)

    assert result.has_drift is True
    assert result.changes == (
        NullRateChange(column_name="region", baseline_null_rate=0.05, current_null_rate=0.25),
    )
    assert result.changes[0].delta == pytest.approx(0.20)


def test_null_rate_decrease_past_threshold_is_also_flagged():
    """Drift compares absolute distance, not just increases — a sudden
    drop (e.g. nulls silently backfilled upstream) is just as worth
    flagging as a rise."""
    baseline = make_report([make_column("region", 0.30)])
    current = make_report([make_column("region", 0.05)])  # -0.25

    result = detect_null_rate_drift(baseline, current, threshold=0.10)

    assert result.has_drift is True
    assert result.changes[0].delta == pytest.approx(-0.25)


def test_null_rate_change_within_threshold_is_not_flagged():
    baseline = make_report([make_column("region", 0.10)])
    current = make_report([make_column("region", 0.13)])  # +0.03, threshold 0.10

    result = detect_null_rate_drift(baseline, current, threshold=0.10)

    assert result.changes == ()
    assert result.has_drift is False


# --- Explicit boundary cases -----------------------------------------------


def test_null_rate_change_exactly_at_threshold_is_not_flagged():
    """The boundary itself is inclusive of "not flagged" — a delta exactly
    equal to the threshold does not exceed it. This mirrors the
    null_rate_threshold *rule*'s own <= convention (Day 8): the limit is
    itself acceptable, only strictly exceeding it counts as a violation."""
    baseline = make_report([make_column("region", 0.10)])
    current = make_report([make_column("region", 0.20)])  # delta == 0.10 exactly

    result = detect_null_rate_drift(baseline, current, threshold=0.10)

    assert result.changes == ()
    assert result.has_drift is False


def test_null_rate_change_just_over_threshold_is_flagged():
    baseline = make_report([make_column("region", 0.10)])
    current = make_report([make_column("region", 0.2001)])  # delta just over 0.10

    result = detect_null_rate_drift(baseline, current, threshold=0.10)

    assert result.has_drift is True
    assert result.changes[0].column_name == "region"


def test_zero_threshold_flags_any_nonzero_change():
    baseline = make_report([make_column("region", 0.10)])
    current = make_report([make_column("region", 0.1001)])

    result = detect_null_rate_drift(baseline, current, threshold=0.0)

    assert result.has_drift is True


def test_threshold_of_one_never_flags():
    """The maximum possible delta between two rates in [0, 1] is 1.0, so a
    threshold of exactly 1.0 can never be exceeded — a boundary worth
    locking in explicitly."""
    baseline = make_report([make_column("region", 0.0)])
    current = make_report([make_column("region", 1.0)])

    result = detect_null_rate_drift(baseline, current, threshold=1.0)

    assert result.has_drift is False


# --- Column scoping ----------------------------------------------------


def test_columns_only_present_in_one_report_are_ignored():
    """Added/removed columns are schema_drift's concern, not this
    module's — a column missing from one side simply isn't compared."""
    baseline = make_report([make_column("region", 0.10), make_column("only_baseline", 0.50)])
    current = make_report([make_column("region", 0.10), make_column("only_current", 0.90)])

    result = detect_null_rate_drift(baseline, current, threshold=0.05)

    assert result.changes == ()
    assert result.has_drift is False


def test_multiple_changed_columns_are_sorted_by_name():
    baseline = make_report([make_column("z_col", 0.0), make_column("a_col", 0.0)])
    current = make_report([make_column("z_col", 0.5), make_column("a_col", 0.5)])

    result = detect_null_rate_drift(baseline, current, threshold=0.1)

    assert [c.column_name for c in result.changes] == ["a_col", "z_col"]


# --- Threshold validation / defaults ------------------------------------


def test_default_threshold_is_used_when_not_specified():
    baseline = make_report([make_column("region", 0.0)])
    current = make_report([make_column("region", DEFAULT_THRESHOLD + 0.01)])

    result = detect_null_rate_drift(baseline, current)

    assert result.threshold == DEFAULT_THRESHOLD
    assert result.has_drift is True


def test_negative_threshold_raises_clear_error():
    baseline = make_report([make_column("region", 0.0)])
    current = make_report([make_column("region", 0.0)])

    with pytest.raises(NullDriftError, match="between 0 and 1"):
        detect_null_rate_drift(baseline, current, threshold=-0.1)


def test_threshold_above_one_raises_clear_error():
    baseline = make_report([make_column("region", 0.0)])
    current = make_report([make_column("region", 0.0)])

    with pytest.raises(NullDriftError, match="between 0 and 1"):
        detect_null_rate_drift(baseline, current, threshold=1.5)
