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

import math
from collections.abc import Sequence
from dataclasses import dataclass

import duckdb
import pandas as pd

from app.core.errors import FilePulseError
from app.core.normalize import canonical_text
from app.core.sql_utils import quote_ident

# When the net change is smaller than this fraction of the gross movement
# (the sum of every segment's absolute change), "X% of the change came from
# segment Y" stops being meaningful: the denominator is a small difference of
# large offsetting moves, so shares run to thousands of percent (review
# finding H-3). Such a result is a *redistribution* between segments.
REDISTRIBUTION_RATIO = 0.05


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

    segment: tuple[tuple[str, str | None], ...]
    baseline_value: float
    current_value: float
    change: float
    contribution_pct: float
    # What the segment's change would have been had it moved exactly like the
    # overall total (baseline_value * overall growth), and how far its actual
    # change is from that. A segment that merely grew with everything else has
    # `excess_change` near 0 even if its raw `change` is the biggest. The
    # excess values of all segments sum to 0 (review finding F4).
    expected_change: float = 0.0
    excess_change: float = 0.0

    @property
    def change_pct(self) -> float | None:
        """This segment's own growth rate; None for a segment with no baseline."""
        return self.change / self.baseline_value if self.baseline_value != 0 else None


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
    gross_movement: float = 0.0

    @property
    def overall_change_pct(self) -> float | None:
        """Growth of the whole metric; None when the baseline total is 0."""
        return self.total_change / self.total_baseline if self.total_baseline != 0 else None

    @property
    def top_excess_segment(self) -> SegmentContribution | None:
        """The segment whose movement differs most from the overall trend
        (largest |excess_change|), or None if nothing differs."""
        if not self.segments:
            return None
        best = min(
            self.segments,
            key=lambda s: (
                -round(abs(s.excess_change), 9),
                tuple("" if v is None else v for _, v in s.segment),
            ),
        )
        return best if round(abs(best.excess_change), 9) > 0 else None

    @property
    def is_redistribution(self) -> bool:
        """True if segments moved a lot but nearly cancelled out, so shares
        of the *net* change would be meaningless (see REDISTRIBUTION_RATIO)."""
        return self.gross_movement > 0 and abs(self.total_change) < (
            REDISTRIBUTION_RATIO * self.gross_movement
        )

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

    baseline_frame = _prepare(baseline_df, metric_column, dimension_columns)
    current_frame = _prepare(current_df, metric_column, dimension_columns)

    con = duckdb.connect(database=":memory:")
    try:
        con.register("baseline", baseline_frame)
        con.register("current", current_frame)

        sql = _build_segment_contribution_sql(metric_column, dimension_columns)
        cursor = con.execute(sql)
        rows = cursor.fetchall()
        column_names = [d[0] for d in cursor.description]
    finally:
        con.close()

    raw = []
    for row in rows:
        row_dict = dict(zip(column_names, row, strict=True))
        baseline_value = float(row_dict["baseline_sum"])
        current_value = float(row_dict["current_sum"])
        segment_key = tuple((dim, row_dict[dim]) for dim in dimension_columns)
        raw.append((segment_key, baseline_value, current_value, current_value - baseline_value))

    # Totals are built from the segments themselves, so "the segments add up
    # to the total" holds by construction instead of depending on two
    # separately computed SUMs agreeing to the last bit.
    total_baseline = math.fsum(r[1] for r in raw)
    total_current = math.fsum(r[2] for r in raw)
    gross_movement = math.fsum(abs(r[3]) for r in raw)
    total_change = math.fsum(r[3] for r in raw)
    if abs(total_change) <= 1e-9 * max(gross_movement, 1.0):
        total_change = 0.0  # float noise, not a real change

    growth = (total_change / total_baseline) if total_baseline != 0 else 0.0
    segments = [
        SegmentContribution(
            segment=key,
            baseline_value=b,
            current_value=c,
            change=change,
            contribution_pct=(change / total_change) if total_change != 0 else 0.0,
            expected_change=b * growth,
            excess_change=change - b * growth,
        )
        for key, b, c, change in raw
    ]

    # Biggest mover first. Ties (common: equal and opposite moves, or no net
    # change at all) are broken by direction - segments moving *with* the
    # total first - then by label, so the same data always reports the same
    # top segment whatever order the rows arrived in (review finding M-3).
    direction = (total_change > 0) - (total_change < 0)

    def sort_key(seg: SegmentContribution):
        label = tuple("" if value is None else value for _, value in seg.segment)
        return (-round(abs(seg.change), 9), -(seg.change * direction), label)

    segments.sort(key=sort_key)

    return SegmentContributionResult(
        metric_column=metric_column,
        dimension_columns=tuple(dimension_columns),
        total_baseline=total_baseline,
        total_current=total_current,
        total_change=total_change,
        segments=tuple(segments),
        gross_movement=gross_movement,
    )


def _prepare(
    df: pd.DataFrame, metric_column: str, dimension_columns: Sequence[str]
) -> pd.DataFrame:
    """The metric as numbers and each dimension as canonical text.

    Dimensions go through `canonical_text` so a column that is integer in one
    file and text (or float-with-blank) in the other can still be joined
    (review findings H-2, H-4). A metric with no readable numbers at all is
    rejected instead of summing to a misleading zero (H-1).
    """
    raw_metric = df[metric_column]
    metric = pd.to_numeric(raw_metric, errors="coerce")
    # Infinity is not a measurement: left in, it turns every total and share into
    # inf/NaN. Treat it as missing, like any other unreadable value.
    metric = metric.replace([float("inf"), float("-inf")], float("nan"))
    if metric.notna().sum() == 0 and raw_metric.notna().sum() > 0:
        raise SegmentContributionError(f"Column {metric_column!r} has no numeric values to sum.")
    frame = pd.DataFrame({metric_column: metric})
    for column in dimension_columns:
        frame[column] = canonical_text(df[column])
    return frame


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
