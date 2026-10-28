"""Dataset profiling via DuckDB.

Given a DataFrame and a DatasetProject config, computes row/column counts,
per-column null/distinct stats, numeric summaries for metric columns,
primary-key duplicate counts, and date-column min/max — all via SQL run
against a DuckDB in-memory connection, not through pandas. Pure Python +
SQL — no Streamlit imports. See docs/adr/0001.

Every query is built as an explicit, readable string and kept on the
returned ProfileReport (`.sql_statements`) so the UI (or a curious
developer) can inspect exactly what ran.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import duckdb
import pandas as pd

from app.core.config import DatasetProject, validate_against_schema
from app.core.ingestion import infer_column_type
from app.core.sql_utils import execute_and_map, quote_ident


@dataclass(frozen=True)
class ColumnProfile:
    """Null/distinct-value stats and inferred type for a single column.

    `inferred_type` reuses `ingestion.infer_column_type()` rather than
    re-running schema inference independently — the same reuse-not-
    duplicate reasoning already applied for the `expected_data_type` rule
    (see `rules/engine.py`). Added specifically so a `ProfileReport` alone
    carries enough information for schema-drift detection (see
    `app/core/drift/schema_drift.py`) without needing a separate
    `ColumnSchema` list threaded through as well.
    """

    name: str
    null_count: int
    null_rate: float
    distinct_count: int
    inferred_type: str


@dataclass(frozen=True)
class MetricSummary:
    """Numeric summary stats for a single metric column."""

    name: str
    mean: float | None
    std: float | None
    min: float | None
    max: float | None


@dataclass(frozen=True)
class ProfileReport:
    """The full profiling result for one dataset + config combination."""

    row_count: int
    column_count: int
    columns: tuple[ColumnProfile, ...]
    metric_summaries: tuple[MetricSummary, ...]
    primary_key_duplicate_group_count: int
    primary_key_duplicate_row_count: int
    date_min: str | None
    date_max: str | None
    date_unparseable_count: int
    sql_statements: dict[str, str]


def profile_dataset(df: pd.DataFrame, project: DatasetProject) -> ProfileReport:
    """Profile `df` according to the column roles defined in `project`.

    Raises ConfigError (via validate_against_schema) if `project` references
    a column that isn't actually present in `df`.
    """
    validate_against_schema(project, list(df.columns))

    con = duckdb.connect(database=":memory:")
    try:
        con.register("dataset", df)
        sql_statements: dict[str, str] = {}

        row_count_sql = "SELECT COUNT(*) FROM dataset"
        sql_statements["row_count"] = row_count_sql
        row_count = con.execute(row_count_sql).fetchone()[0]

        # Column count is plain DataFrame metadata — no aggregation needed,
        # so there's no SQL query for it.
        column_count = len(df.columns)

        columns_sql = _build_column_profile_sql(df.columns)
        sql_statements["column_profiles"] = columns_sql
        columns = _run_column_profile_query(con, columns_sql, df.columns, row_count, df)

        if project.metric_columns:
            metrics_sql = _build_metric_summary_sql(project.metric_columns)
            sql_statements["metric_summaries"] = metrics_sql
            metric_summaries = tuple(
                _run_metric_summary_query(con, metrics_sql, project.metric_columns)
            )
        else:
            metric_summaries = ()

        dup_group_sql, dup_row_sql = _build_duplicate_sql(project.primary_key)
        sql_statements["primary_key_duplicate_groups"] = dup_group_sql
        sql_statements["primary_key_duplicate_rows"] = dup_row_sql
        duplicate_group_count = con.execute(dup_group_sql).fetchone()[0]
        duplicate_row_count = con.execute(dup_row_sql).fetchone()[0]

        date_sql = _build_date_summary_sql(project.date_column)
        sql_statements["date_summary"] = date_sql
        date_min, date_max, date_unparseable_count = con.execute(date_sql).fetchone()

        return ProfileReport(
            row_count=row_count,
            column_count=column_count,
            columns=tuple(columns),
            metric_summaries=metric_summaries,
            primary_key_duplicate_group_count=duplicate_group_count,
            primary_key_duplicate_row_count=duplicate_row_count,
            date_min=str(date_min) if date_min is not None else None,
            date_max=str(date_max) if date_max is not None else None,
            date_unparseable_count=date_unparseable_count,
            sql_statements=sql_statements,
        )
    finally:
        con.close()


# --- SQL builders ------------------------------------------------------
#
# Kept as small, single-purpose functions so each query stays readable and
# independently testable, and so the exact SQL text can be surfaced to the
# UI via ProfileReport.sql_statements.


def _build_column_profile_sql(columns: Sequence[str]) -> str:
    """One wide aggregation query: null count and distinct count per column.

    `COUNT(*) - COUNT(col)` counts NULLs (COUNT(col) skips them);
    `COUNT(DISTINCT col)` counts distinct non-null values.
    """
    parts = []
    for col in columns:
        ident = quote_ident(col)
        parts.append(f"COUNT(*) - COUNT({ident}) AS {quote_ident(col + '__null_count')}")
        parts.append(f"COUNT(DISTINCT {ident}) AS {quote_ident(col + '__distinct_count')}")
    return "SELECT " + ",\n       ".join(parts) + "\nFROM dataset"


def _run_column_profile_query(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    columns: Sequence[str],
    row_count: int,
    df: pd.DataFrame,
) -> list[ColumnProfile]:
    values = execute_and_map(con, sql)

    profiles = []
    for col in columns:
        null_count = int(values[f"{col}__null_count"])
        distinct_count = int(values[f"{col}__distinct_count"])
        null_rate = (null_count / row_count) if row_count else 0.0
        profiles.append(
            ColumnProfile(
                name=col,
                null_count=null_count,
                null_rate=null_rate,
                distinct_count=distinct_count,
                inferred_type=infer_column_type(df[col]),
            )
        )
    return profiles


def _build_metric_summary_sql(metric_columns: Sequence[str]) -> str:
    """One wide aggregation query: mean/std/min/max per metric column.

    Each value is TRY_CAST to DOUBLE first so the query is robust even if a
    metric column ended up with an object/string dtype in the DataFrame —
    non-numeric entries become NULL and are excluded, matching how the
    other aggregates already treat missing data. Infinite values are excluded
    the same way (see below).
    """
    parts = []
    for col in metric_columns:
        raw = f"TRY_CAST({quote_ident(col)} AS DOUBLE)"
        # Infinity is not a measurement. Left in, the mean is infinite and
        # STDDEV_SAMP raises "out of range" on some DuckDB versions, which
        # would abort the whole profile - so only finite values are summarised.
        cast_expr = f"CASE WHEN isfinite({raw}) THEN {raw} END"
        parts.append(f"AVG({cast_expr}) AS {quote_ident(col + '__mean')}")
        parts.append(f"STDDEV_SAMP({cast_expr}) AS {quote_ident(col + '__std')}")
        parts.append(f"MIN({cast_expr}) AS {quote_ident(col + '__min')}")
        parts.append(f"MAX({cast_expr}) AS {quote_ident(col + '__max')}")
    return "SELECT " + ",\n       ".join(parts) + "\nFROM dataset"


def _finite_or_none(value: float | None) -> float | None:
    """NaN and +/-infinity are not statistics a reader can use (an infinite value
    in the column makes the mean infinite and the std NaN); show "no value"."""
    if value is None or not math.isfinite(value):
        return None
    return value


def _run_metric_summary_query(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    metric_columns: Sequence[str],
) -> list[MetricSummary]:
    values = execute_and_map(con, sql)

    return [
        MetricSummary(
            name=col,
            mean=_finite_or_none(values[f"{col}__mean"]),
            std=_finite_or_none(values[f"{col}__std"]),
            min=_finite_or_none(values[f"{col}__min"]),
            max=_finite_or_none(values[f"{col}__max"]),
        )
        for col in metric_columns
    ]


def _build_duplicate_sql(primary_key: str) -> tuple[str, str]:
    """Two views of primary-key duplication:

    - group count: how many distinct key values appear more than once —
      a straightforward GROUP BY ... HAVING COUNT(*) > 1.
    - row count: how many rows belong to one of those duplicated key
      values — computed with a window function (COUNT(*) OVER (PARTITION
      BY key)) so every row keeps its own group's occurrence count, then
      filtered in an outer SELECT.
    """
    ident = quote_ident(primary_key)

    group_sql = (
        "SELECT COUNT(*) FROM (\n"
        f"    SELECT {ident}\n"
        "    FROM dataset\n"
        f"    WHERE {ident} IS NOT NULL\n"
        f"    GROUP BY {ident}\n"
        "    HAVING COUNT(*) > 1\n"
        ") AS duplicated_keys"
    )

    row_sql = (
        "WITH pk_counts AS (\n"
        f"    SELECT {ident} AS pk_value,\n"
        f"           COUNT(*) OVER (PARTITION BY {ident}) AS occurrence_count\n"
        "    FROM dataset\n"
        ")\n"
        "SELECT COUNT(*) FROM pk_counts WHERE occurrence_count > 1 AND pk_value IS NOT NULL"
    )

    return group_sql, row_sql


def _build_date_summary_sql(date_column: str) -> str:
    """Min/max of the date column (cast defensively with TRY_CAST) plus a
    count of non-null values that failed to cast as a date, using the
    standard SQL FILTER clause on the aggregate.
    """
    ident = quote_ident(date_column)
    return (
        "SELECT\n"
        f"    MIN(TRY_CAST({ident} AS DATE)) AS date_min,\n"
        f"    MAX(TRY_CAST({ident} AS DATE)) AS date_max,\n"
        "    COUNT(*) FILTER (\n"
        f"        WHERE {ident} IS NOT NULL AND TRY_CAST({ident} AS DATE) IS NULL\n"
        "    ) AS unparseable_count\n"
        "FROM dataset"
    )
