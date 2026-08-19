"""Unit tests for app.core.profiler — DuckDB-backed dataset profiling.

Expected values are computed independently (plain Python / the stdlib
`statistics` module) from the same input lists, deliberately not via
pandas or DuckDB, so the checks are a genuine cross-check of the SQL
rather than a comparison against another implementation of the same logic.
"""

import statistics

import pandas as pd
import pytest

from app.core.config import ConfigError, create_dataset_project
from app.core.profiler import profile_dataset

# --- Fixture dataset ---------------------------------------------------
#
# order_id:   1, 2, 3, 4, 5, 5        -> one duplicated key (5), 2 rows involved
# order_date: 5 valid ISO dates + one None + one unparseable string
# region:     2 distinct values, no nulls
# revenue:    5 non-null values (one None) -> mean/std/min/max computed below
# units:      6 distinct, no nulls

ORDER_IDS = [1, 2, 3, 4, 5, 5]
ORDER_DATES = ["2024-01-01", "2024-01-02", "2024-01-03", None, "2024-01-05", "bad-date"]
REGIONS = ["West", "East", "West", "East", "West", "West"]
REVENUES = [100.0, 200.0, None, 400.0, 500.0, 600.0]
UNITS = [1, 2, 3, 4, 5, 6]

REVENUE_VALUES = [v for v in REVENUES if v is not None]  # [100, 200, 400, 500, 600]


def make_df() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "order_id": ORDER_IDS,
            "order_date": ORDER_DATES,
            "region": REGIONS,
            "revenue": REVENUES,
            "units": UNITS,
        }
    )


def make_project(**overrides):
    defaults = {
        "name": "Test Project",
        "primary_key": "order_id",
        "date_column": "order_date",
        "dimension_columns": ["region"],
        "metric_columns": ["revenue", "units"],
        "available_columns": ["order_id", "order_date", "region", "revenue", "units"],
    }
    defaults.update(overrides)
    return create_dataset_project(**defaults)


# --- Row / column counts ------------------------------------------------


def test_row_and_column_counts():
    report = profile_dataset(make_df(), make_project())

    assert report.row_count == 6
    assert report.column_count == 5


# --- Per-column null / distinct stats -----------------------------------


def test_column_null_and_distinct_stats():
    report = profile_dataset(make_df(), make_project())
    by_name = {c.name: c for c in report.columns}

    # order_id: no nulls; values [1,2,3,4,5,5] -> 5 distinct
    assert by_name["order_id"].null_count == 0
    assert by_name["order_id"].null_rate == pytest.approx(0.0)
    assert by_name["order_id"].distinct_count == 5

    # order_date: 1 null (None); 5 distinct non-null values (incl. "bad-date")
    assert by_name["order_date"].null_count == 1
    assert by_name["order_date"].null_rate == pytest.approx(1 / 6)
    assert by_name["order_date"].distinct_count == 5

    # region: no nulls; 2 distinct values
    assert by_name["region"].null_count == 0
    assert by_name["region"].distinct_count == 2

    # revenue: 1 null; 5 distinct non-null values
    assert by_name["revenue"].null_count == 1
    assert by_name["revenue"].null_rate == pytest.approx(1 / 6)
    assert by_name["revenue"].distinct_count == 5

    # units: no nulls; 6 distinct values (all unique)
    assert by_name["units"].null_count == 0
    assert by_name["units"].distinct_count == 6


def test_all_columns_in_dataframe_are_profiled():
    """Every column in the DataFrame gets a ColumnProfile, not just the
    ones referenced by the project config."""
    report = profile_dataset(make_df(), make_project())
    profiled_names = {c.name for c in report.columns}
    assert profiled_names == {"order_id", "order_date", "region", "revenue", "units"}


def test_column_profile_includes_inferred_type():
    """ColumnProfile.inferred_type reuses ingestion.infer_column_type() —
    added so a ProfileReport alone carries enough information for
    schema-drift detection (Day 12) without a separate ColumnSchema list."""
    report = profile_dataset(make_df(), make_project())
    by_name = {c.name: c for c in report.columns}

    assert by_name["order_id"].inferred_type == "integer"
    assert by_name["region"].inferred_type == "string"
    # revenue's values [100.0, 200.0, None, 400.0, 500.0, 600.0] are all
    # whole numbers, so infer_column_type's rule correctly calls it
    # "integer", not "float" — matching the exact behavior confirmed for
    # this same rule in ingestion.py and reused (not reimplemented) here.
    assert by_name["revenue"].inferred_type == "integer"
    assert by_name["units"].inferred_type == "integer"
    # order_date has one unparseable value ("bad-date"), so per
    # infer_column_type's conservative rule it falls back to "string".
    assert by_name["order_date"].inferred_type == "string"


# --- Metric summaries (mean/std/min/max) --------------------------------


def test_metric_summary_stats_match_hand_calculated_values():
    report = profile_dataset(make_df(), make_project())
    by_name = {m.name: m for m in report.metric_summaries}

    expected_mean = statistics.mean(REVENUE_VALUES)  # 360.0
    expected_std = statistics.stdev(REVENUE_VALUES)  # sample stdev, ddof=1
    expected_min = min(REVENUE_VALUES)  # 100.0
    expected_max = max(REVENUE_VALUES)  # 600.0

    revenue = by_name["revenue"]
    assert revenue.mean == pytest.approx(expected_mean)
    assert revenue.std == pytest.approx(expected_std)
    assert revenue.min == pytest.approx(expected_min)
    assert revenue.max == pytest.approx(expected_max)

    expected_units_mean = statistics.mean(UNITS)
    expected_units_std = statistics.stdev(UNITS)
    units = by_name["units"]
    assert units.mean == pytest.approx(expected_units_mean)
    assert units.std == pytest.approx(expected_units_std)
    assert units.min == pytest.approx(min(UNITS))
    assert units.max == pytest.approx(max(UNITS))


def test_no_metric_columns_returns_empty_summaries():
    project = make_project(metric_columns=[])
    report = profile_dataset(make_df(), project)

    assert report.metric_summaries == ()
    assert "metric_summaries" not in report.sql_statements


# --- Primary key duplicates ----------------------------------------------


def test_primary_key_duplicate_counts():
    report = profile_dataset(make_df(), make_project())

    # Only order_id=5 is duplicated (appears twice); 2 rows involved.
    assert report.primary_key_duplicate_group_count == 1
    assert report.primary_key_duplicate_row_count == 2


def test_no_duplicates_when_primary_key_is_unique():
    df = make_df().copy()
    df["order_id"] = [1, 2, 3, 4, 5, 6]  # make all keys unique
    report = profile_dataset(df, make_project())

    assert report.primary_key_duplicate_group_count == 0
    assert report.primary_key_duplicate_row_count == 0


def test_multiple_duplicate_groups():
    df = pd.DataFrame(
        {
            "order_id": [1, 1, 2, 2, 2, 3],  # groups 1 and 2 duplicated
            "order_date": ["2024-01-01"] * 6,
            "region": ["A"] * 6,
            "revenue": [10.0] * 6,
            "units": [1] * 6,
        }
    )
    project = make_project(available_columns=list(df.columns))
    report = profile_dataset(df, project)

    assert report.primary_key_duplicate_group_count == 2  # keys 1 and 2
    assert report.primary_key_duplicate_row_count == 5  # 2 rows + 3 rows


# --- Date min/max/unparseable --------------------------------------------


def test_date_min_max_and_unparseable_count():
    report = profile_dataset(make_df(), make_project())

    # Valid dates: 2024-01-01, 2024-01-02, 2024-01-03, 2024-01-05
    # (None is a null, not "unparseable"; "bad-date" is unparseable.)
    assert report.date_min == "2024-01-01"
    assert report.date_max == "2024-01-05"
    assert report.date_unparseable_count == 1


def test_all_valid_dates_have_zero_unparseable_count():
    df = pd.DataFrame(
        {
            "order_id": [1, 2, 3],
            "order_date": ["2023-06-01", "2023-06-15", "2023-06-30"],
            "region": ["A", "B", "A"],
            "revenue": [1.0, 2.0, 3.0],
            "units": [1, 2, 3],
        }
    )
    project = make_project(available_columns=list(df.columns))
    report = profile_dataset(df, project)

    assert report.date_min == "2023-06-01"
    assert report.date_max == "2023-06-30"
    assert report.date_unparseable_count == 0


# --- SQL inspectability --------------------------------------------------


def test_sql_statements_are_present_and_use_required_techniques():
    """Confirms the profiler actually issues real SQL exercising
    aggregation, GROUP BY ... HAVING, and a window function — not just
    that the final numbers happen to be correct."""
    report = profile_dataset(make_df(), make_project())

    assert "row_count" in report.sql_statements
    assert "column_profiles" in report.sql_statements
    assert "metric_summaries" in report.sql_statements
    assert "primary_key_duplicate_groups" in report.sql_statements
    assert "primary_key_duplicate_rows" in report.sql_statements
    assert "date_summary" in report.sql_statements

    assert "COUNT(*)" in report.sql_statements["row_count"]

    column_sql = report.sql_statements["column_profiles"]
    assert "COUNT(DISTINCT" in column_sql

    metric_sql = report.sql_statements["metric_summaries"]
    assert "AVG(" in metric_sql
    assert "STDDEV_SAMP(" in metric_sql

    group_sql = report.sql_statements["primary_key_duplicate_groups"]
    assert "GROUP BY" in group_sql
    assert "HAVING COUNT(*) > 1" in group_sql

    row_sql = report.sql_statements["primary_key_duplicate_rows"]
    assert "OVER (PARTITION BY" in row_sql

    date_sql = report.sql_statements["date_summary"]
    assert "FILTER" in date_sql
    assert "TRY_CAST" in date_sql


# --- Validation against schema --------------------------------------------


def test_profile_dataset_rejects_config_with_column_missing_from_dataframe():
    """If the DataFrame's columns don't actually match what the project
    config expects (e.g. a stale config applied to a different file), the
    profiler must fail clearly rather than raise a raw KeyError from
    DuckDB or silently produce wrong stats."""
    df = make_df().drop(columns=["revenue"])
    project = make_project()  # still references "revenue" as a metric

    with pytest.raises(ConfigError, match="revenue"):
        profile_dataset(df, project)
