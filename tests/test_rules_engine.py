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

from app.core.rules.engine import RuleEngineError, evaluate_rules
from app.core.rules.result import RuleStatus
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
    assert "order_id" in result.explanation
    assert result.observed_value == "0"
    assert result.expected_value == "0"


def test_uniqueness_fails_when_duplicates_present(con):
    df = pd.DataFrame({"order_id": [1, 1, 2, 3]})
    rule = RuleDefinition(rule_id="r2", column_name="order_id", rule_type=RuleType.UNIQUENESS)

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert result.offending_row_count == 2  # both rows with order_id=1
    assert result.observed_value == "2"
    assert result.expected_value == "0"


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
    assert result.observed_value == "2"
    assert result.expected_value == "0"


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
    # observed_value reports the actual minimum found, not just a count.
    assert result.observed_value == "10.0"
    assert result.expected_value == ">= 0"


def test_min_value_fails_when_some_values_below_minimum(con):
    df = pd.DataFrame({"price": [10, -5, 30, -1]})
    rule = RuleDefinition(
        rule_id="r8", column_name="price", rule_type=RuleType.MIN_VALUE, parameters={"min_value": 0}
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert result.offending_row_count == 2
    assert result.observed_value == "-5.0"  # the actual (worst) minimum found
    assert result.expected_value == ">= 0"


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
    # No numeric value was ever observed, so there's nothing to report.
    assert result.observed_value is None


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
    assert "within" in result.explanation
    assert result.observed_value == f"{recent} (5 day(s) old)"
    assert result.expected_value == "<= 30 day(s) old"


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
    assert "exceeding" in result.explanation
    assert result.observed_value == f"{stale} (400 day(s) old)"
    assert result.expected_value == "<= 30 day(s) old"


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
    assert "no valid dates" in result.explanation
    assert result.offending_row_count is None
    assert result.observed_value == "no valid dates"
    assert result.expected_value == "<= 30 day(s) old"


# =========================================================================
# Engine-level behavior (not specific to one rule type)
# =========================================================================


def test_unsupported_rule_type_raises_clear_error(con, monkeypatch):
    """All eight RuleType members are implemented as of Day 8, so there is
    no real unsupported rule_type left to construct — pydantic's schema
    validation wouldn't even allow one. Simulate a hypothetical future
    (not-yet-implemented) rule type by removing one entry from the
    registry, to confirm the engine still fails loudly rather than
    silently skipping the rule or raising a raw KeyError.
    """
    import app.core.rules.engine as engine_module

    monkeypatch.delitem(engine_module._SQL_BUILDERS, RuleType.NOT_NULL)

    df = pd.DataFrame({"a": [1, 2, 3]})
    rule = RuleDefinition(rule_id="r13", column_name="a", rule_type=RuleType.NOT_NULL)

    with pytest.raises(RuleEngineError, match="not_null"):
        evaluate_rules(df, con, [rule])


def test_missing_column_produces_violation_not_a_crash(con):
    """A rule can legitimately reference a column that isn't in this
    particular DataFrame (e.g. a stale saved rule applied to a new file).
    That must be reported as a result, not raise."""
    df = pd.DataFrame({"a": [1, 2, 3]})
    rule = RuleDefinition(rule_id="r14", column_name="does_not_exist", rule_type=RuleType.NOT_NULL)

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert "not present" in result.explanation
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


# =========================================================================
# null_rate_threshold
# =========================================================================


def test_null_rate_threshold_passes_when_rate_below_limit(con):
    df = pd.DataFrame({"region": ["A", "B", "C", "D", "E", None]})  # 1/6 null
    rule = RuleDefinition(
        rule_id="n1",
        column_name="region",
        rule_type=RuleType.NULL_RATE_THRESHOLD,
        parameters={"max_null_rate": 0.5},
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.offending_row_count == 1
    assert result.observed_value == "16.7%"
    assert result.expected_value == "<= 50.0%"


def test_null_rate_threshold_fails_when_rate_exceeds_limit(con):
    df = pd.DataFrame({"region": ["A", None, None, None, "E", "F"]})  # 3/6 null
    rule = RuleDefinition(
        rule_id="n2",
        column_name="region",
        rule_type=RuleType.NULL_RATE_THRESHOLD,
        parameters={"max_null_rate": 0.1},
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert result.offending_row_count == 3
    assert result.observed_value == "50.0%"
    assert result.expected_value == "<= 10.0%"


def test_null_rate_threshold_all_nulls_at_exact_limit_passes(con):
    """Edge case: null rate exactly equals the threshold (100% null, limit
    100%) — the comparison is <=, so this is a boundary pass, not a fail."""
    df = pd.DataFrame({"region": [None, None, None]})
    rule = RuleDefinition(
        rule_id="n3",
        column_name="region",
        rule_type=RuleType.NULL_RATE_THRESHOLD,
        parameters={"max_null_rate": 1.0},
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.offending_row_count == 3


# =========================================================================
# column_presence
# =========================================================================


def test_column_presence_passes_when_column_exists(con):
    df = pd.DataFrame({"customer_id": [1, 2, 3]})
    rule = RuleDefinition(
        rule_id="p1", column_name="customer_id", rule_type=RuleType.COLUMN_PRESENCE
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.observed_value == "present"
    assert result.expected_value == "present"


def test_column_presence_fails_when_column_missing(con):
    df = pd.DataFrame({"customer_id": [1, 2, 3]})
    rule = RuleDefinition(
        rule_id="p2", column_name="customer_name", rule_type=RuleType.COLUMN_PRESENCE
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert "not present" in result.explanation
    assert result.observed_value == "missing"
    assert result.expected_value == "present"


def test_column_presence_passes_even_if_column_is_entirely_null(con):
    """Edge case: column_presence only checks existence, not content — an
    all-null column still counts as present. Contrast with not_null,
    which would fail on the exact same data."""
    df = pd.DataFrame({"customer_id": [None, None, None]})
    rule = RuleDefinition(
        rule_id="p3", column_name="customer_id", rule_type=RuleType.COLUMN_PRESENCE
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS


# =========================================================================
# expected_data_type
# =========================================================================


def test_expected_data_type_passes_when_type_matches(con):
    df = pd.DataFrame({"revenue": [100.5, 200.0, 300.25]})
    rule = RuleDefinition(
        rule_id="t1",
        column_name="revenue",
        rule_type=RuleType.EXPECTED_DATA_TYPE,
        parameters={"expected_type": "float"},
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.observed_value == "float"
    assert result.expected_value == "float"


def test_expected_data_type_fails_when_type_mismatches(con):
    df = pd.DataFrame({"revenue": ["not", "a", "number"]})
    rule = RuleDefinition(
        rule_id="t2",
        column_name="revenue",
        rule_type=RuleType.EXPECTED_DATA_TYPE,
        parameters={"expected_type": "integer"},
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert "'string'" in result.explanation
    assert "'integer'" in result.explanation
    assert result.observed_value == "string"
    assert result.expected_value == "integer"


def test_expected_data_type_all_null_column_infers_as_string(con):
    """Edge case: an entirely empty/null column infers as 'string' (see
    ingestion.infer_column_type's fallback rule) — confirms engine.py
    reuses that exact behavior rather than a divergent local rule."""
    df = pd.DataFrame({"notes": [None, None, None]})
    rule = RuleDefinition(
        rule_id="t3",
        column_name="notes",
        rule_type=RuleType.EXPECTED_DATA_TYPE,
        parameters={"expected_type": "string"},
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS


# =========================================================================
# row_count_range
# =========================================================================


def test_row_count_range_passes_within_bounds(con):
    df = pd.DataFrame({"a": range(50)})
    rule = RuleDefinition(
        rule_id="c1",
        rule_type=RuleType.ROW_COUNT_RANGE,
        parameters={"min_rows": 10, "max_rows": 100},
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS
    assert result.column_name is None
    assert result.observed_value == "50"
    assert result.expected_value == "[10, 100]"


def test_row_count_range_fails_below_minimum(con):
    df = pd.DataFrame({"a": range(3)})
    rule = RuleDefinition(
        rule_id="c2", rule_type=RuleType.ROW_COUNT_RANGE, parameters={"min_rows": 10}
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.FAIL
    assert "below the minimum" in result.explanation
    assert result.observed_value == "3"
    assert result.expected_value == ">= 10"


def test_row_count_range_exact_boundary_passes(con):
    """Edge case: row count exactly equal to min_rows is inclusive, not a
    violation."""
    df = pd.DataFrame({"a": range(10)})
    rule = RuleDefinition(
        rule_id="c3", rule_type=RuleType.ROW_COUNT_RANGE, parameters={"min_rows": 10}
    )

    result = _evaluate_one(df, con, rule)

    assert result.status == RuleStatus.PASS


# =========================================================================
# Registry completeness (all 8 rule types from ADR-0002 are supported)
# =========================================================================


def test_all_eight_rule_types_are_evaluable_without_raising(con):
    """One minimal, valid rule per RuleType — confirms every rule type
    ADR-0002 defines actually runs end-to-end through evaluate_rules
    without hitting the "unsupported rule_type" guard, and that the
    registry-based dispatch needed no special-casing to reach full
    coverage."""
    df = pd.DataFrame(
        {
            "id": [1, 2, 3],
            "amount": [10.0, 20.0, 30.0],
            "event_date": ["2024-01-01", "2024-01-02", "2024-01-03"],
        }
    )
    rules = [
        RuleDefinition(rule_id="a1", column_name="id", rule_type=RuleType.UNIQUENESS),
        RuleDefinition(rule_id="a2", column_name="id", rule_type=RuleType.NOT_NULL),
        RuleDefinition(
            rule_id="a3",
            column_name="amount",
            rule_type=RuleType.MIN_VALUE,
            parameters={"min_value": 0},
        ),
        RuleDefinition(
            rule_id="a4",
            column_name="event_date",
            rule_type=RuleType.MAX_DATE_AGE,
            parameters={"max_age_days": 10_000},
        ),
        RuleDefinition(
            rule_id="a5",
            column_name="amount",
            rule_type=RuleType.NULL_RATE_THRESHOLD,
            parameters={"max_null_rate": 0.5},
        ),
        RuleDefinition(rule_id="a6", column_name="id", rule_type=RuleType.COLUMN_PRESENCE),
        RuleDefinition(
            rule_id="a7",
            column_name="amount",
            rule_type=RuleType.EXPECTED_DATA_TYPE,
            parameters={"expected_type": "float"},
        ),
        RuleDefinition(
            rule_id="a8", rule_type=RuleType.ROW_COUNT_RANGE, parameters={"min_rows": 1}
        ),
    ]

    results = evaluate_rules(df, con, rules)

    assert len(results) == len(RuleType)
    assert {r.rule_type for r in results} == set(RuleType)
    assert all(r.status in (RuleStatus.PASS, RuleStatus.WARNING, RuleStatus.FAIL) for r in results)


def test_every_result_has_the_formal_ruleresult_shape(con):
    """Day 10: every rule type must produce a RuleResult with the same
    consistent set of fields populated in a sensible way — rule_id and
    explanation always non-empty strings; observed_value/expected_value
    either both present or (rarely) None, never silently omitted for one
    rule type but not another. This is what "used consistently" means in
    practice, checked directly rather than just inferred from individual
    rule-type tests passing."""
    df = pd.DataFrame(
        {
            "id": [1, 2, 3],
            "amount": [10.0, 20.0, 30.0],
            "event_date": ["2024-01-01", "2024-01-02", "2024-01-03"],
        }
    )
    rules = [
        RuleDefinition(rule_id="a1", column_name="id", rule_type=RuleType.UNIQUENESS),
        RuleDefinition(rule_id="a2", column_name="id", rule_type=RuleType.NOT_NULL),
        RuleDefinition(
            rule_id="a3",
            column_name="amount",
            rule_type=RuleType.MIN_VALUE,
            parameters={"min_value": 0},
        ),
        RuleDefinition(
            rule_id="a4",
            column_name="event_date",
            rule_type=RuleType.MAX_DATE_AGE,
            parameters={"max_age_days": 10_000},
        ),
        RuleDefinition(
            rule_id="a5",
            column_name="amount",
            rule_type=RuleType.NULL_RATE_THRESHOLD,
            parameters={"max_null_rate": 0.5},
        ),
        RuleDefinition(rule_id="a6", column_name="id", rule_type=RuleType.COLUMN_PRESENCE),
        RuleDefinition(
            rule_id="a7",
            column_name="amount",
            rule_type=RuleType.EXPECTED_DATA_TYPE,
            parameters={"expected_type": "float"},
        ),
        RuleDefinition(
            rule_id="a8", rule_type=RuleType.ROW_COUNT_RANGE, parameters={"min_rows": 1}
        ),
    ]

    results = evaluate_rules(df, con, rules)

    for result in results:
        assert isinstance(result.rule_id, str) and result.rule_id
        assert isinstance(result.explanation, str) and result.explanation
        assert result.status in (RuleStatus.PASS, RuleStatus.WARNING, RuleStatus.FAIL)
        assert result.rule_type is not None
        assert result.severity is not None
        # expected_value is populated for every one of the 8 rule types in
        # this run (none of them hit the "no valid dates"-style None case
        # here), so it should never be silently missing.
        assert result.expected_value is not None
