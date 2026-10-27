"""Segment contribution analysis: given a metric that's changed between a
baseline and current dataset, break the change down by dimension-column
segment to identify which segment(s) drove it — e.g. "71% of the decline
came from Store 14, Furniture category."

This is meant to be run *after* another drift check (volume_drift,
distribution_drift, or a rule's min_value/max_value check on the same
metric) has already flagged that something changed — this module doesn't
decide whether a change is "drift"; it explains one that's already known
about. It takes the two raw DataFrames directly (not a ProfileReport),
since attributing a change to specific segments needs the actual
row-level data, not summary statistics.

The aggregation is always SUM: a segment's "contribution" to a total
change is only mathematically well-defined (contributions summing to
exactly 100% of the total change) when the underlying statistic is
additive across segments. Sums decompose that way; means, medians, and
other statistics don't.

Built on DuckDB (`GROUP BY` per side, then a `FULL OUTER JOIN` so a
segment present in only one of the two DataFrames — brand new, or
disappeared entirely — is still included, with the missing side's sum
treated as 0), consistent with how the rest of app/core does aggregation.
Pure Python + SQL — no Streamlit imports. See docs/adr/0001.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import duckdb
import pandas as pd

from app.core.errors import FilePulseError
from app.core.sql_utils import quote_ident


class SegmentContributionError(FilePulseError):
    """Raised for invalid segment-contribution inputs (e.g. no dimension
    columns given)."""


@dataclass(frozen=True)
class SegmentContribution:
    """One segment's (a specific combination of dimension-column values)
    share of the total change in the metric.

    `segment` is an ordered tuple of (dimension_column, value) pairs, in
    the same order as `SegmentContributionResult.dimension_columns` — e.g.
    `(("store", "14"), ("category", "Furniture"))`. `contribution_pct` is
    a fraction (0.71 = 71%), not a percentage, matching every other
    threshold/fraction in this codebase; it can be negative (this segment
    moved in the *opposite* direction from the overall change — e.g. this
    segment grew while the total declined, partially offsetting the
    decline) or exceed 1.0 in magnitude (this segment moved more than the
    net total, offset by other segments moving the other way).
    """

    segment: tuple[tuple[str, str], ...]
    baseline_value: float
    current_value: float
    change: float
    contribution_pct: float


@dataclass(frozen=True)
class SegmentContributionResult:
    """The full breakdown of one metric's change, by segment.

    `segments` is sorted by `abs(contribution_pct)` descending — the
    biggest driver of the change first, matching how this is meant to be
    read ("what's the #1 contributor?"). Every segment present in either
    DataFrame is included, even ones with zero change (their
    `contribution_pct` is simply 0.0) — this module doesn't decide which
    segments are "interesting," it reports the complete, exact
    decomposition; a caller can filter or take the top N.

    `sum(s.change for s in segments) == total_change` exactly (segments
    partition the data completely), which is the identity the tests
    verify to confirm the arithmetic is actually correct, not just
    plausible-looking.
    """

    metric_column: str
    dimension_columns: tuple[str, ...]
    total_baseline: float
    total_current: float
    total_change: float
    segments: tuple[SegmentContribution, ...]

    @property
    def top_segment(self) -> SegmentContribution | None:
        return self.segments[0] if self.segments else None


def analyze_segment_contribution(
    baseline_df: pd.DataFrame,
    current_df: pd.DataFrame,
    metric_column: str,
    dimension_columns: Sequence[str],
) -> SegmentContributionResult:
    """Break down the change in `SUM(metric_column)` between `baseline_df`
    and `current_df` by every combination of values in `dimension_columns`.

    If the overall total didn't change at all (`total_change == 0`), every
    segment's `contribution_pct` is defined as `0.0` rather than raising
    a division-by-zero error — "what fraction of no change does this
    segment explain" has no meaningful answer, and 0.0 is a safe,
    documented default rather than an exception for what can be a
    legitimate (if uninteresting) input.

    Raises:
        SegmentContributionError: if `dimension_columns` is empty.
    """
    if not dimension_columns:
        raise SegmentContributionError(
            "At least one dimension column is required to break down a metric change."
        )

    con = duckdb.connect(database=":memory:")
    try:
        con.register("baseline", baseline_df)
        con.register("current", current_df)

        metric_ident = quote_ident(metric_column)
        total_baseline = float(
            con.execute(f"SELECT COALESCE(SUM({metric_ident}), 0) FROM baseline").fetchone()[0]
        )
        total_current = float(
            con.execute(f"SELECT COALESCE(SUM({metric_ident}), 0) FROM current").fetchone()[0]
        )
        total_change = total_current - total_baseline

        sql = _build_segment_contribution_sql(metric_column, dimension_columns)
        cursor = con.execute(sql)
        rows = cursor.fetchall()
        column_names = [d[0] for d in cursor.description]

        segments = []
        for row in rows:
            row_dict = dict(zip(column_names, row, strict=True))
            baseline_value = float(row_dict["baseline_sum"])
            current_value = float(row_dict["current_sum"])
            change = current_value - baseline_value
            contribution_pct = (change / total_change) if total_change != 0 else 0.0
            segment_key = tuple((dim, row_dict[dim]) for dim in dimension_columns)
            segments.append(
                SegmentContribution(
                    segment=segment_key,
                    baseline_value=baseline_value,
                    current_value=current_value,
                    change=change,
                    contribution_pct=contribution_pct,
                )
            )

        segments.sort(key=lambda s: abs(s.contribution_pct), reverse=True)

        return SegmentContributionResult(
            metric_column=metric_column,
            dimension_columns=tuple(dimension_columns),
            total_baseline=total_baseline,
            total_current=total_current,
            total_change=total_change,
            segments=tuple(segments),
        )
    finally:
        con.close()


def _build_segment_contribution_sql(metric_column: str, dimension_columns: Sequence[str]) -> str:
    """One GROUP BY aggregate per side, joined with FULL OUTER JOIN so a
    segment present in only one side (brand new, or entirely disappeared)
    is still included, with the missing side's sum coalesced to 0.

    `IS NOT DISTINCT FROM` (rather than `=`) on the join condition so two
    NULL dimension values are correctly treated as matching — plain `=`
    would treat NULL = NULL as unknown, silently splitting a NULL-valued
    segment into two disconnected join misses instead of one segment.
    """
    metric_ident = quote_ident(metric_column)
    dim_idents = [quote_ident(c) for c in dimension_columns]
    dim_select = ", ".join(dim_idents)
    join_conditions = " AND ".join(f"b.{d} IS NOT DISTINCT FROM c.{d}" for d in dim_idents)
    coalesced_dims = ", ".join(f"COALESCE(b.{d}, c.{d}) AS {d}" for d in dim_idents)

    return (
        "WITH baseline_agg AS (\n"
        f"    SELECT {dim_select}, SUM({metric_ident}) AS baseline_sum\n"
        "    FROM baseline\n"
        f"    GROUP BY {dim_select}\n"
        "),\n"
        "current_agg AS (\n"
        f"    SELECT {dim_select}, SUM({metric_ident}) AS current_sum\n"
        "    FROM current\n"
        f"    GROUP BY {dim_select}\n"
        ")\n"
        f"SELECT {coalesced_dims},\n"
        "       COALESCE(b.baseline_sum, 0) AS baseline_sum,\n"
        "       COALESCE(c.current_sum, 0) AS current_sum\n"
        "FROM baseline_agg b\n"
        f"FULL OUTER JOIN current_agg c ON {join_conditions}"
    )
