"""Error and boundary paths in app.core that other tests did not reach
(Day 23 coverage pass). Each test names the behaviour it protects."""

import io

import duckdb
import pandas as pd
import pytest
from pydantic import ValidationError

from app.core.config import ConfigError, DatasetProject
from app.core.drift import pipeline
from app.core.drift.pipeline import DriftType, run_drift_checks
from app.core.ingestion import IngestionError, load_csv
from app.core.rules.engine import evaluate_rules
from app.core.rules.schema import RuleDefinition, RuleSeverity, RuleType


def test_config_json_with_nan_is_rejected_with_a_clear_message():
    text = '{"name": NaN, "primary_key": "a", "date_column": "b"}'

    with pytest.raises(ConfigError, match="NaN"):
        DatasetProject.from_json(text)


def _row_count_rule(**parameters):
    return RuleDefinition(
        rule_id="row_count_range__dataset",
        column_name=None,
        rule_type=RuleType.ROW_COUNT_RANGE,
        parameters=parameters,
        severity=RuleSeverity.ERROR,
    )


def _evaluate(rule, rows):
    con = duckdb.connect()
    try:
        return evaluate_rules(pd.DataFrame({"a": range(rows)}), con, [rule])[0]
    finally:
        con.close()


def test_row_count_range_with_only_a_minimum_or_only_a_maximum():
    only_min = _evaluate(_row_count_rule(min_rows=5), rows=3)
    only_max = _evaluate(_row_count_rule(max_rows=2), rows=3)

    assert only_min.status.value == "fail" and ">= 5" in only_min.expected_value
    assert only_max.status.value == "fail" and "<= 2" in only_max.expected_value


def test_row_count_range_rejects_non_numeric_and_contradictory_limits():
    for bad in ({"min_rows": "ten"}, {"min_rows": True}, {"min_rows": 5, "max_rows": 1}, {}):
        with pytest.raises(ValidationError):
            _row_count_rule(**bad)


def test_rule_parameters_must_be_finite_numbers():
    with pytest.raises(ValidationError, match="finite"):
        RuleDefinition(
            rule_id="min_value__a",
            column_name="a",
            rule_type=RuleType.MIN_VALUE,
            parameters={"min_value": float("inf")},
            severity=RuleSeverity.ERROR,
        )


def test_header_with_no_columns_is_a_clear_error():
    with pytest.raises(IngestionError):
        load_csv(io.BytesIO(b"\n\n\n"))


PROJECT = DatasetProject(
    name="t",
    primary_key="id",
    date_column="d",
    dimension_columns=("g",),
    metric_columns=("m",),
)


def _frame(values):
    return pd.DataFrame(
        {
            "id": range(len(values)),
            "d": "2024-01-01",
            "g": [g for g, _ in values],
            "m": [m for _, m in values],
        }
    )


def test_a_crashing_distribution_check_becomes_a_warning_not_an_abort(monkeypatch):
    def boom(*args, **kwargs):
        raise ValueError("simulated failure")

    monkeypatch.setattr(pipeline, "_distribution_findings", boom)
    base = _frame([("a", 1.0)] * 5)

    findings = run_drift_checks(base, base, PROJECT)

    failed = [f for f in findings if f.drift_type == DriftType.DISTRIBUTION]
    assert len(failed) == 1
    assert "Could not run the distribution check" in failed[0].explanation
    assert "simulated failure" in failed[0].explanation


def test_equal_and_opposite_segment_moves_are_reported_as_a_redistribution():
    # a: -80 and b: +80 net to 0, so "X% of the change" would be meaningless.
    baseline = _frame([("a", 100.0)] * 30 + [("b", 100.0)] * 30)
    current = _frame([("a", 20.0)] * 30 + [("b", 180.0)] * 30)

    findings = run_drift_checks(baseline, current, PROJECT)

    assert any("redistributed" in f.explanation for f in findings)


def test_offsetting_wording_when_the_top_segment_moves_against_the_total():
    # The finding text is built directly: a share below zero means the segment moved
    # against the overall change, which the data-driven path rarely produces.
    from app.core.drift.pipeline import _contribution_finding
    from app.core.drift.segment_contribution import SegmentContribution, SegmentContributionResult

    against = SegmentContribution(
        segment=(("g", "a"),),
        baseline_value=100.0,
        current_value=140.0,
        change=40.0,
        contribution_pct=-2.0,
    )
    result = SegmentContributionResult(
        metric_column="m",
        dimension_columns=("g",),
        total_baseline=200.0,
        total_current=180.0,
        total_change=-20.0,
        segments=(against,),
        gross_movement=60.0,
    )

    finding = _contribution_finding(result)

    assert "moved against the overall decline" in finding.explanation
    assert "offsetting 200%" in finding.explanation


def test_top_excess_segment_is_none_for_an_empty_result():
    from app.core.drift.segment_contribution import SegmentContributionResult

    empty = SegmentContributionResult(
        metric_column="m",
        dimension_columns=("g",),
        total_baseline=0.0,
        total_current=0.0,
        total_change=0.0,
        segments=(),
    )

    assert empty.top_excess_segment is None and empty.top_segment is None
