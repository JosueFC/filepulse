"""Unit tests for app.core.rules.engine — evaluating rules against data.

Per rule type: one passing case, one failing case, one edge case. Plus
engine-level behavior that doesn't belong to any single rule type:
unsupported rule types, missing columns, severity-to-status mapping, and
result ordering.
"""

from datetime import date, timedelta

import duckdb
import pandas as pd
import pytest

from app.core.rules.engine import RuleEngineError, RuleStatus, evaluate_rules
from app.core.rules.schema import RuleDefinition, RuleSeverity, RuleType


@pytest.fixture
def con():
    connection = duckdb.connect(database=":memory:")
    yield connection
    connection.close()


def _evaluate_one(df: pd.DataFrame, con: duckdb.DuckDBPyConnection, rule: RuleDefinition):
    return evaluate_rules(df, con, [rule])[0]


# =========================================================================
# uniqueness
# =========================================================================


def test_uniqueness_passes_when_all_values_distinct(con):
    df = pd.DataFrame({"order_id": [1, 2, 3, 4]})
    rule = RuleDefinition(rule_id="r1", column_name="order_id", rule_type=RuleType.UNIQUENESS)

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.offending_row_count == 0
    assert "order_id" in result.message


def test_uniqueness_fails_when_duplicates_present(con):
    df = pd.DataFrame({"order_id": [1, 1, 2, 3]})
    rule = RuleDefinition(rule_id="r2", column_name="order_id", rule_type=RuleType.UNIQUENESS)

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert result.offending_row_count == 2  # both rows with order_id=1


def test_uniqueness_single_row_passes():
    """Edge case: a single-row dataset is trivially unique — confirms the
    window-function SQL doesn't misbehave at n=1."""
    df = pd.DataFrame({"order_id": [1]})
    rule = RuleDefinition(rule_id="r3", column_name="order_id", rule_type=RuleType.UNIQUENESS)
    con = duckdb.connect(database=":memory:")

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.offending_row_count == 0


# =========================================================================
# not_null
# =========================================================================


def test_not_null_passes_when_no_nulls(con):
    df = pd.DataFrame({"email": ["a@x.com", "b@x.com", "c@x.com"]})
    rule = RuleDefinition(rule_id="r4", column_name="email", rule_type=RuleType.NOT_NULL)

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.offending_row_count == 0


def test_not_null_fails_when_some_nulls_present(con):
    df = pd.DataFrame({"email": ["a@x.com", None, "c@x.com", None]})
    rule = RuleDefinition(rule_id="r5", column_name="email", rule_type=RuleType.NOT_NULL)

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert result.offending_row_count == 2


def test_not_null_all_nulls_fails_with_full_row_count(con):
    """Edge case: every value in the column is null."""
    df = pd.DataFrame({"email": [None, None, None]})
    rule = RuleDefinition(rule_id="r6", column_name="email", rule_type=RuleType.NOT_NULL)

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert result.offending_row_count == 3


# =========================================================================
# min_value
# =========================================================================


def test_min_value_passes_when_all_values_meet_minimum(con):
    df = pd.DataFrame({"price": [10, 20, 30]})
    rule = RuleDefinition(
        rule_id="r7", column_name="price", rule_type=RuleType.MIN_VALUE, parameters={"min_value": 0}
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.offending_row_count == 0


def test_min_value_fails_when_some_values_below_minimum(con):
    df = pd.DataFrame({"price": [10, -5, 30, -1]})
    rule = RuleDefinition(
        rule_id="r8", column_name="price", rule_type=RuleType.MIN_VALUE, parameters={"min_value": 0}
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert result.offending_row_count == 2


def test_min_value_all_nulls_passes():
    """Edge case: an entirely null column has nothing to compare against
    the minimum, so it passes — TRY_CAST(NULL) < x is NULL, not true, so
    no row counts as offending. Deliberately shows why min_value and
    not_null are separate rules: this dataset would still fail not_null."""
    df = pd.DataFrame({"price": [None, None, None]})
    rule = RuleDefinition(
        rule_id="r9", column_name="price", rule_type=RuleType.MIN_VALUE, parameters={"min_value": 0}
    )
    con = duckdb.connect(database=":memory:")

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.offending_row_count == 0


# =========================================================================
# max_date_age
# =========================================================================


def test_max_date_age_passes_when_latest_date_is_recent(con):
    recent = (date.today() - timedelta(days=5)).isoformat()
    df = pd.DataFrame({"order_date": ["2020-01-01", recent]})
    rule = RuleDefinition(
        rule_id="r10",
        column_name="order_date",
        rule_type=RuleType.MAX_DATE_AGE,
        parameters={"max_age_days": 30},
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.offending_row_count is None
    assert "within" in result.message


def test_max_date_age_fails_when_latest_date_is_stale(con):
    stale = (date.today() - timedelta(days=400)).isoformat()
    df = pd.DataFrame({"order_date": ["2020-01-01", stale]})
    rule = RuleDefinition(
        rule_id="r11",
        column_name="order_date",
        rule_type=RuleType.MAX_DATE_AGE,
        parameters={"max_age_days": 30},
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert "exceeding" in result.message


def test_max_date_age_all_nulls_or_unparseable_fails(con):
    """Edge case: no valid date anywhere in the column — freshness can't
    be confirmed, so this is treated as a failure rather than a pass."""
    df = pd.DataFrame({"order_date": [None, "not-a-date", None]})
    rule = RuleDefinition(
        rule_id="r12",
        column_name="order_date",
        rule_type=RuleType.MAX_DATE_AGE,
        parameters={"max_age_days": 30},
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert "no valid dates" in result.message
    assert result.offending_row_count is None


# =========================================================================
# Engine-level behavior (not specific to one rule type)
# =========================================================================


def test_unsupported_rule_type_raises_clear_error(con):
    """column_presence isn't one of the 4 implemented rule types yet."""
    df = pd.DataFrame({"a": [1, 2, 3]})
    rule = RuleDefinition(rule_id="r13", column_name="a", rule_type=RuleType.COLUMN_PRESENCE)

    with pytest.raises(RuleEngineError, match="column_presence"):
        evaluate_rules(df, con, [rule])


def test_missing_column_produces_violation_not_a_crash(con):
    """A rule can legitimately reference a column that isn't in this
    particular DataFrame (e.g. a stale saved rule applied to a new file).
    That must be reported as a result, not raise."""
    df = pd.DataFrame({"a": [1, 2, 3]})
    rule = RuleDefinition(rule_id="r14", column_name="does_not_exist", rule_type=RuleType.NOT_NULL)

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert "not present" in result.message
    assert result.offending_row_count is None


def test_missing_column_respects_warning_severity(con):
    df = pd.DataFrame({"a": [1, 2, 3]})
    rule = RuleDefinition(
        rule_id="r15",
        column_name="does_not_exist",
        rule_type=RuleType.NOT_NULL,
        severity=RuleSeverity.WARNING,
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.WARNING


def test_error_severity_violation_maps_to_fail(con):
    df = pd.DataFrame({"email": [None]})
    rule = RuleDefinition(
        rule_id="r16", column_name="email", rule_type=RuleType.NOT_NULL, severity=RuleSeverity.ERROR
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL


def test_warning_severity_violation_maps_to_warning(con):
    df = pd.DataFrame({"email": [None]})
    rule = RuleDefinition(
        rule_id="r17",
        column_name="email",
        rule_type=RuleType.NOT_NULL,
        severity=RuleSeverity.WARNING,
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.WARNING


def test_info_severity_violation_maps_to_warning(con):
    """There's no separate 'info' status — info and warning severities
    both surface as RuleStatus.WARNING when violated."""
    df = pd.DataFrame({"email": [None]})
    rule = RuleDefinition(
        rule_id="r18", column_name="email", rule_type=RuleType.NOT_NULL, severity=RuleSeverity.INFO
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.WARNING


def test_passing_rule_is_always_pass_regardless_of_severity(con):
    df = pd.DataFrame({"email": ["a@x.com"]})
    rule = RuleDefinition(
        rule_id="r19", column_name="email", rule_type=RuleType.NOT_NULL, severity=RuleSeverity.ERROR
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS


def test_evaluate_rules_returns_results_in_input_order(con):
    df = pd.DataFrame({"a": [1, 2], "b": [3, None]})
    rules = [
        RuleDefinition(rule_id="first", column_name="a", rule_type=RuleType.NOT_NULL),
        RuleDefinition(rule_id="second", column_name="b", rule_type=RuleType.NOT_NULL),
        RuleDefinition(rule_id="third", column_name="a", rule_type=RuleType.UNIQUENESS),
    ]

    results = evaluate_rules(df, con, rules)

    assert [r.rule_id for r in results] == ["first", "second", "third"]


def test_evaluate_rules_with_empty_rule_list_returns_empty_list(con):
    df = pd.DataFrame({"a": [1, 2, 3]})

    results = evaluate_rules(df, con, [])

    assert results == []


def test_evaluate_rules_reuses_connection_across_calls(con):
    """Registering a new DataFrame under the same view name on a reused
    connection should reflect the new data, not the old."""
    df1 = pd.DataFrame({"a": [1, 1, 1]})
    rule = RuleDefinition(rule_id="r20", column_name="a", rule_type=RuleType.UNIQUENESS)
    first = _evaluate_one(df1, con, rule)
    assert first.status == RuleStatus.FAIL

    df2 = pd.DataFrame({"a": [1, 2, 3]})
    second = _evaluate_one(df2, con, rule)
    assert second.status == RuleStatus.PASS
