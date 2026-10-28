"""Cardinality drift: new or disappeared categorical values in dimension
columns between two profiling runs.

Unlike schema_drift and null_drift, this doesn't operate on a
ProfileReport. ProfileReport deliberately only stores summary stats
(counts, rates) — not the full set of distinct values a column contains,
since that could be unbounded for a high-cardinality column (see
profiler.py's own docstring). Dimension columns are the exception: by
definition they're expected to be low-cardinality categorical columns
(region, status, category, ...), so capturing their actual value sets is
cheap and exactly what "new/disappeared value" detection needs.

This module therefore has its own small "compute" step
(`get_distinct_values`, backed by DuckDB) alongside its "compare" step
(`detect_cardinality_drift`, pure — no DB access, easy to unit test with
plain sets). `detect_cardinality_drift_from_dataframes` wires the two
together for the common case of comparing two actual DataFrames.

Pure Python + SQL — no Streamlit imports. See docs/adr/0001.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import duckdb
import pandas as pd

from app.core.normalize import canonical_text
from app.core.sql_utils import quote_ident


@dataclass(frozen=True)
class CardinalityChange:
    """A single dimension column whose set of distinct values changed.

    `new_values` and `disappeared_values` are sorted tuples — deterministic,
    diffable output, independent of set iteration order. A value that
    appears in both baseline and current is in neither list; only values
    unique to one side are reported.
    """

    column_name: str
    new_values: tuple[str, ...]
    disappeared_values: tuple[str, ...]


@dataclass(frozen=True)
class CardinalityDriftResult:
    """Which dimension columns gained or lost categorical values.

    `changes` only contains columns that actually had a new or
    disappeared value — a column whose value set is identical between the
    two runs is simply absent from this list. Sorted by column name.
    """

    changes: tuple[CardinalityChange, ...]

    @property
    def has_drift(self) -> bool:
        return bool(self.changes)


def detect_cardinality_drift(
    baseline_values: Mapping[str, frozenset[str]],
    current_values: Mapping[str, frozenset[str]],
) -> CardinalityDriftResult:
    """Compare pre-computed distinct-value sets, one entry per column.

    Only columns present in *both* mappings are compared — a column
    missing from one side entirely is schema_drift's concern (added/
    removed column), not this module's. Takes plain `{column: set_of_values}`
    mappings rather than a DataFrame so the comparison itself stays pure
    and fast to test; see `get_distinct_values`/
    `detect_cardinality_drift_from_dataframes` below for the DuckDB-backed
    half that actually produces these mappings from real data.
    """
    common_columns = sorted(set(baseline_values) & set(current_values))

    changes = []
    for name in common_columns:
        baseline_set = baseline_values[name]
        current_set = current_values[name]
        new_values = tuple(sorted(current_set - baseline_set))
        disappeared_values = tuple(sorted(baseline_set - current_set))
        if new_values or disappeared_values:
            changes.append(
                CardinalityChange(
                    column_name=name,
                    new_values=new_values,
                    disappeared_values=disappeared_values,
                )
            )

    return CardinalityDriftResult(changes=tuple(changes))


def get_distinct_values(
    con: duckdb.DuckDBPyConnection, df: pd.DataFrame, column: str
) -> frozenset[str]:
    """Query the distinct non-null values of `column` in `df`, as strings.

    Registers `df` on `con` as the view "dataset", matching the same
    convention profiler.py and rules/engine.py use.
    """
    # Canonical text first, so 1 and 1.0 are the same value (review H-2).
    con.register("dataset", pd.DataFrame({column: canonical_text(df[column])}))
    ident = quote_ident(column)
    rows = con.execute(f"SELECT DISTINCT {ident} FROM dataset WHERE {ident} IS NOT NULL").fetchall()
    return frozenset(str(row[0]) for row in rows)


def detect_cardinality_drift_from_dataframes(
    baseline_df: pd.DataFrame,
    current_df: pd.DataFrame,
    dimension_columns: Sequence[str],
) -> CardinalityDriftResult:
    """Convenience wrapper: extract distinct values from two DataFrames for
    the given dimension columns, then compare them.

    A dimension column missing from one of the two DataFrames is silently
    skipped for this comparison (its presence/absence is schema_drift's
    concern) rather than raising — the same "only compare what's common"
    behavior `detect_cardinality_drift` already has for its input
    mappings.
    """
    baseline_con = duckdb.connect(database=":memory:")
    current_con = duckdb.connect(database=":memory:")
    try:
        baseline_values = {
            col: get_distinct_values(baseline_con, baseline_df, col)
            for col in dimension_columns
            if col in baseline_df.columns
        }
        current_values = {
            col: get_distinct_values(current_con, current_df, col)
            for col in dimension_columns
            if col in current_df.columns
        }
    finally:
        baseline_con.close()
        current_con.close()

    return detect_cardinality_drift(baseline_values, current_values)
