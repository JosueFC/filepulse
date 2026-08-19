"""Unit tests for app.core.drift.cardinality_drift.

`detect_cardinality_drift` is tested directly against plain
{column: frozenset(values)} mappings — no DuckDB needed for the pure
comparison logic. `get_distinct_values` and
`detect_cardinality_drift_from_dataframes` are tested separately against
small real DataFrames, since they're the DuckDB-backed half.
"""

import duckdb
import pandas as pd

from app.core.drift.cardinality_drift import (
    CardinalityChange,
    detect_cardinality_drift,
    detect_cardinality_drift_from_dataframes,
    get_distinct_values,
)

# --- detect_cardinality_drift (pure comparison) ----------------------------


def test_no_drift_when_value_sets_are_identical():
    baseline = {"region": frozenset({"West", "East"})}
    current = {"region": frozenset({"West", "East"})}

    result = detect_cardinality_drift(baseline, current)

    assert result.changes == ()
    assert result.has_drift is False


def test_new_value_is_detected():
    baseline = {"region": frozenset({"West", "East"})}
    current = {"region": frozenset({"West", "East", "South"})}

    result = detect_cardinality_drift(baseline, current)

    assert result.has_drift is True
    assert result.changes == (
        CardinalityChange(column_name="region", new_values=("South",), disappeared_values=()),
    )


def test_disappeared_value_is_detected():
    baseline = {"region": frozenset({"West", "East", "North"})}
    current = {"region": frozenset({"West", "East"})}

    result = detect_cardinality_drift(baseline, current)

    assert result.has_drift is True
    assert result.changes == (
        CardinalityChange(column_name="region", new_values=(), disappeared_values=("North",)),
    )


def test_both_new_and_disappeared_values_in_same_column():
    baseline = {"status": frozenset({"pending", "shipped"})}
    current = {"status": frozenset({"pending", "cancelled"})}

    result = detect_cardinality_drift(baseline, current)

    assert result.changes == (
        CardinalityChange(
            column_name="status",
            new_values=("cancelled",),
            disappeared_values=("shipped",),
        ),
    )


def test_multiple_new_values_are_sorted():
    baseline = {"region": frozenset({"West"})}
    current = {"region": frozenset({"West", "South", "North"})}

    result = detect_cardinality_drift(baseline, current)

    assert result.changes[0].new_values == ("North", "South")


def test_multiple_columns_changed_are_sorted_by_column_name():
    baseline = {
        "z_col": frozenset({"a"}),
        "a_col": frozenset({"a"}),
    }
    current = {
        "z_col": frozenset({"b"}),
        "a_col": frozenset({"b"}),
    }

    result = detect_cardinality_drift(baseline, current)

    assert [c.column_name for c in result.changes] == ["a_col", "z_col"]


def test_unchanged_column_is_not_included_alongside_changed_one():
    baseline = {"region": frozenset({"West"}), "status": frozenset({"open"})}
    current = {"region": frozenset({"West"}), "status": frozenset({"closed"})}

    result = detect_cardinality_drift(baseline, current)

    assert len(result.changes) == 1
    assert result.changes[0].column_name == "status"


def test_column_only_present_in_one_side_is_ignored():
    """A column missing from one mapping entirely is schema_drift's
    concern (added/removed column), not this module's."""
    baseline = {"region": frozenset({"West"}), "only_baseline": frozenset({"x"})}
    current = {"region": frozenset({"West"}), "only_current": frozenset({"y"})}

    result = detect_cardinality_drift(baseline, current)

    assert result.has_drift is False


def test_empty_mappings_have_no_drift():
    result = detect_cardinality_drift({}, {})

    assert result.has_drift is False


# --- get_distinct_values (DuckDB-backed) -----------------------------------


def test_get_distinct_values_excludes_nulls():
    df = pd.DataFrame({"region": ["West", "East", None, "West"]})
    con = duckdb.connect(database=":memory:")

    values = get_distinct_values(con, df, "region")

    assert values == frozenset({"West", "East"})


def test_get_distinct_values_single_row():
    df = pd.DataFrame({"region": ["West"]})
    con = duckdb.connect(database=":memory:")

    values = get_distinct_values(con, df, "region")

    assert values == frozenset({"West"})


# --- detect_cardinality_drift_from_dataframes (integration) ----------------


def test_from_dataframes_detects_new_and_disappeared_values():
    baseline_df = pd.DataFrame({"region": ["West", "East", "West", "North"]})
    current_df = pd.DataFrame({"region": ["West", "East", "South", "South"]})

    result = detect_cardinality_drift_from_dataframes(baseline_df, current_df, ["region"])

    assert result.has_drift is True
    change = result.changes[0]
    assert change.column_name == "region"
    assert change.new_values == ("South",)
    assert change.disappeared_values == ("North",)


def test_from_dataframes_no_drift_when_values_match():
    baseline_df = pd.DataFrame({"region": ["West", "East"]})
    current_df = pd.DataFrame(
        {"region": ["East", "West", "West"]}
    )  # same set, different order/counts

    result = detect_cardinality_drift_from_dataframes(baseline_df, current_df, ["region"])

    assert result.has_drift is False


def test_from_dataframes_skips_a_dimension_column_missing_from_one_side():
    baseline_df = pd.DataFrame({"region": ["West"], "product": ["Widget"]})
    current_df = pd.DataFrame({"region": ["West"]})  # "product" dropped

    # Should not raise — the missing column is simply not compared here.
    result = detect_cardinality_drift_from_dataframes(
        baseline_df, current_df, ["region", "product"]
    )

    assert result.has_drift is False


def test_from_dataframes_with_multiple_dimension_columns():
    baseline_df = pd.DataFrame({"region": ["West", "East"], "product": ["Widget", "Gadget"]})
    current_df = pd.DataFrame({"region": ["West", "East"], "product": ["Widget", "Gizmo"]})

    result = detect_cardinality_drift_from_dataframes(
        baseline_df, current_df, ["region", "product"]
    )

    assert result.has_drift is True
    changed_columns = {c.column_name for c in result.changes}
    assert changed_columns == {"product"}
