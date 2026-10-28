"""Tests for app.core.drift.pipeline — the one-call drift suite (Day 16).

Expected values are worked out by hand in each scenario's comment, not
copied from program output.
"""

import pandas as pd
import pytest

from app.core.config import DatasetProject
from app.core.drift.null_drift import NullDriftError
from app.core.drift.pipeline import DriftConfig, DriftFinding, DriftType, run_drift_checks
from app.core.findings import CheckStatus

PROJECT = DatasetProject(
    name="sales",
    primary_key="id",
    date_column="day",
    dimension_columns=("store", "cat"),
    metric_columns=("rev",),
)


def _frame(rows: list[tuple[str, str, float]]) -> pd.DataFrame:
    """rows of (store, cat, rev) -> a project-shaped DataFrame."""
    return pd.DataFrame(
        {
            "id": range(len(rows)),
            "day": "2024-01-01",
            "store": [r[0] for r in rows],
            "cat": [r[1] for r in rows],
            "rev": [r[2] for r in rows],
        }
    )


def _baseline_rows() -> list[tuple[str, str, float]]:
    # 200 rows, every rev = 10  ->  SUM = 2,000
    #   store A: 100 rows (cat X 50, cat Y 50)
    #   store B: 100 rows (cat X 60, cat Y 40)
    return (
        [("A", "X", 10.0)] * 50
        + [("A", "Y", 10.0)] * 50
        + [("B", "X", 10.0)] * 60
        + [("B", "Y", 10.0)] * 40
    )


def _by_id(findings: list[DriftFinding]) -> dict[str, DriftFinding]:
    return {f.finding_id: f for f in findings}


def test_identical_datasets_yield_one_pass_per_check_and_no_contribution():
    df = _frame(_baseline_rows())

    findings = run_drift_checks(df, df, PROJECT)

    assert [f.drift_type for f in findings] == [
        DriftType.SCHEMA,
        DriftType.NULL_RATE,
        DriftType.VOLUME,
        DriftType.CARDINALITY,
        DriftType.DISTRIBUTION,
    ]
    assert all(f.status == CheckStatus.PASS for f in findings)


def test_revenue_drop_in_one_segment_is_flagged_and_attributed():
    # Current: same 200 rows, but store B's rev falls from 10 to 4.
    #   store B / cat X: 60 rows x (4 - 10) = -360
    #   store B / cat Y: 40 rows x (4 - 10) = -240
    # total change = 1,400 - 2,000 = -600  ->  B/X explains 360/600 = 60%.
    current_rows = (
        [("A", "X", 10.0)] * 50
        + [("A", "Y", 10.0)] * 50
        + [("B", "X", 4.0)] * 60
        + [("B", "Y", 4.0)] * 40
    )

    findings = run_drift_checks(_frame(_baseline_rows()), _frame(current_rows), PROJECT)
    by_id = _by_id(findings)

    # Row count unchanged, so only the distribution of rev triggers the breakdown.
    assert by_id["volume:row_count"].status == CheckStatus.PASS
    assert by_id["distribution:rev"].status == CheckStatus.WARNING
    contribution = by_id["segment_contribution:rev"]
    assert contribution.status == CheckStatus.WARNING
    assert contribution.explanation == (
        "60% of the decline in rev (2,000.00 → 1,400.00) came from store=B, cat=X."
        " Adjusted for the overall trend (-30.0%), the most unusual mover is "
        "store=B, cat=X (-60.0%, -180.00 beyond its proportional share)."
    )
    assert contribution.observed_value == "+60.0% (-360.00)"
    assert contribution.expected_value == "total change -600.00"
    assert findings[-1] is contribution  # contribution comes last


def test_volume_drift_triggers_contribution_for_every_metric():
    # Baseline 200 rows (rev 10). Current adds 100 more store-A rows, also
    # rev 10: same distribution, but SUM goes 2,000 -> 3,000.
    # Store A explains all +1,000 -> 100%.
    current_rows = _baseline_rows() + [("A", "X", 10.0)] * 100

    findings = run_drift_checks(
        _frame(_baseline_rows()), _frame(current_rows), PROJECT, DriftConfig(volume_threshold=0.1)
    )
    by_id = _by_id(findings)

    # 200 -> 300 rows = +50% > 10%.
    assert by_id["volume:row_count"].status == CheckStatus.WARNING
    assert "+50.0%" in by_id["volume:row_count"].explanation
    assert by_id["distribution::pass"].status == CheckStatus.PASS
    assert by_id["segment_contribution:rev"].explanation == (
        "100% of the increase in rev (2,000.00 → 3,000.00) came from store=A, cat=X."
        " Adjusted for the overall trend (+50.0%), the most unusual mover is "
        "store=A, cat=X (+200.0%, +750.00 beyond its proportional share)."
    )


def test_volume_exactly_at_threshold_is_not_flagged():
    baseline = _frame([("A", "X", 1.0)] * 100)
    current = _frame([("A", "X", 1.0)] * 110)  # exactly +10%

    by_id = _by_id(run_drift_checks(baseline, current, PROJECT, DriftConfig(volume_threshold=0.1)))

    assert by_id["volume:row_count"].status == CheckStatus.PASS


def test_schema_findings_added_removed_and_type_change():
    baseline = _frame(_baseline_rows()).assign(legacy=1)
    current = _frame(_baseline_rows()).assign(brand_new="x")
    current["cat"] = current["cat"].map({"X": 1, "Y": 2})  # text -> integer

    by_id = _by_id(run_drift_checks(baseline, current, PROJECT))

    assert by_id["schema:added:brand_new"].status == CheckStatus.WARNING
    assert by_id["schema:removed:legacy"].status == CheckStatus.FAIL
    type_change = by_id["schema:type:cat"]
    assert type_change.status == CheckStatus.FAIL
    assert type_change.explanation == "Column 'cat' changed type from string to integer."
    assert (type_change.observed_value, type_change.expected_value) == ("integer", "string")


def test_null_rate_finding_reports_hand_calculated_rates():
    baseline = _frame([("A", "X", 1.0)] * 4)
    current = _frame([("A", "X", 1.0)] * 4)
    current.loc[[0, 1], "store"] = None  # 2 of 4 null = 50%; baseline 0%

    by_id = _by_id(run_drift_checks(baseline, current, PROJECT))

    finding = by_id["null_rate:store"]
    assert finding.status == CheckStatus.WARNING
    assert finding.explanation == "Null rate of 'store' rose from 0.0% to 50.0% (+50.0 points)."
    assert finding.observed_value == "50.0%"


def test_cardinality_finding_lists_new_and_disappeared_values():
    baseline = _frame([("A", "X", 1.0)] * 5 + [("B", "X", 1.0)] * 5)
    current = _frame([("A", "X", 1.0)] * 5 + [("C", "X", 1.0)] * 5)

    finding = _by_id(run_drift_checks(baseline, current, PROJECT))["cardinality:store"]

    assert finding.explanation == "Values of 'store' changed — new: C; disappeared: B."
    assert finding.observed_value == "+1 new, -1 gone"


def test_column_missing_from_current_is_a_finding_not_a_crash():
    baseline = _frame(_baseline_rows())
    current = baseline.drop(columns=["id", "store"])  # primary key + a dimension gone

    by_id = _by_id(run_drift_checks(baseline, current, PROJECT))

    assert by_id["schema:removed:id"].status == CheckStatus.FAIL
    assert by_id["schema:removed:store"].status == CheckStatus.FAIL


def test_metric_with_too_few_values_becomes_a_finding_for_that_metric_only():
    baseline = _frame(_baseline_rows())
    current = _frame(_baseline_rows())
    current["rev"] = [None] * 199 + [10.0]  # a single usable value

    by_id = _by_id(run_drift_checks(baseline, current, PROJECT))

    assert by_id["distribution:rev"].status == CheckStatus.WARNING
    assert "Could not test" in by_id["distribution:rev"].explanation
    assert "schema::pass" in by_id  # the rest of the suite still ran


def test_without_dimension_columns_cardinality_and_contribution_are_skipped():
    project = DatasetProject(name="p", primary_key="id", date_column="day", metric_columns=("rev",))
    baseline = _frame(_baseline_rows())
    current = _frame(_baseline_rows() + [("A", "X", 10.0)] * 100)

    types = {f.drift_type for f in run_drift_checks(baseline, current, project)}

    assert DriftType.CARDINALITY not in types
    assert DriftType.SEGMENT_CONTRIBUTION not in types
    assert DriftType.VOLUME in types


def test_invalid_threshold_raises_the_underlying_check_error():
    df = _frame(_baseline_rows())

    with pytest.raises(NullDriftError):
        run_drift_checks(df, df, PROJECT, DriftConfig(null_rate_threshold=2.0))


def test_large_segment_moving_with_the_trend_is_not_blamed():
    """F4: store A is biggest in raw terms but grows in step with the total;
    the finding must say so and name the segment that is actually unusual."""
    baseline = _frame([("A", "X", 10.0)] * 100 + [("B", "X", 10.0)] * 10 + [("C", "X", 10.0)] * 10)
    # Total 1,200 -> 1,440 (+20%). A 1000 -> 1195, B 100 -> 100, C 100 -> 145.
    current = _frame([("A", "X", 11.95)] * 100 + [("B", "X", 10.0)] * 10 + [("C", "X", 14.5)] * 10)

    findings = run_drift_checks(baseline, current, PROJECT, DriftConfig(volume_threshold=5.0))
    explanation = _by_id(findings)["segment_contribution:rev"].explanation

    assert "came from store=A, cat=X." in explanation
    assert (
        "store=A, cat=X is moving in line with the overall trend (+19.5% vs +20.0%)" in explanation
    )
    assert "the most unusual mover is store=C, cat=X (+45.0%, +25.00 beyond" in explanation
