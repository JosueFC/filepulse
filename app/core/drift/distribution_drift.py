"""Distribution drift: comparing a metric column's distribution between
two profiling runs using the two-sample Kolmogorov-Smirnov test.

Unlike schema_drift/null_drift (which compare scalar stats already on
ProfileReport) or cardinality_drift (which compares distinct-value sets),
this module needs each run's actual numeric values — a KS test compares
whole empirical distributions, not summary statistics. It therefore takes
raw value sequences (or DataFrame columns), not a ProfileReport.

Critically, a KS test's p-value alone is not a safe drift signal: at large
sample sizes, the test becomes powerful enough to detect (as
"statistically significant") distribution differences that are real but
practically meaningless — see ADR-0003 for the full reasoning and why the
KS D statistic itself (already a bounded 0-1 effect size, no separate
metric needed) is used as the practical-significance guard alongside the
p-value. `has_drift` requires *both* gates to fire.

Pure Python + scipy — no DuckDB, no Streamlit imports. See docs/adr/0001
and docs/adr/0003-distribution-drift-effect-size.md.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.stats import ks_2samp

from app.core.errors import FilePulseError

DEFAULT_ALPHA = 0.05
DEFAULT_EFFECT_SIZE_THRESHOLD = 0.07  # was 0.1 until Day 17; see docs/validation-log.md


class DistributionDriftError(FilePulseError):
    """Raised for invalid distribution-drift inputs (bad alpha/threshold,
    or too few non-null values to run a KS test)."""


@dataclass(frozen=True)
class DistributionDriftResult:
    """The outcome of comparing one metric column's distribution.

    `statistic` is the KS D statistic: the maximum distance between the
    two samples' empirical CDFs, bounded in [0, 1] and doubling as the
    effect size (see module docstring / ADR-0003) — no separate effect-
    size metric is computed. `is_statistically_significant` and
    `is_practically_significant` are exposed individually, not just
    folded into `has_drift`, so a caller (or a future report) can explain
    *why* something didn't flag — e.g. "statistically significant but
    below the practical effect-size threshold" is a meaningfully
    different story than "not significant at all."
    """

    column_name: str
    statistic: float
    pvalue: float
    alpha: float
    effect_size_threshold: float
    baseline_size: int
    current_size: int

    @property
    def is_statistically_significant(self) -> bool:
        return self.pvalue < self.alpha

    @property
    def is_practically_significant(self) -> bool:
        return self.statistic > self.effect_size_threshold

    @property
    def has_drift(self) -> bool:
        """True only if the difference is both statistically significant
        AND large enough to matter practically — the effect-size guard
        this module exists to enforce (ADR-0003)."""
        return self.is_statistically_significant and self.is_practically_significant


# More than this share of non-null values failing to read as numbers means
# the column is not really numeric (e.g. "$12.50" prices): say so instead of
# testing the handful of values that did parse.
_MAX_NON_NUMERIC_SHARE = 0.10


def _numeric_values(values: Sequence[float] | pd.Series, side: str) -> np.ndarray:
    """Non-null values as floats, or DistributionDriftError if the column is
    mostly not numeric (review finding H-1: this used to escape as a raw
    ValueError and abort the whole drift run)."""
    series = pd.Series(values).dropna()
    numeric = pd.to_numeric(series, errors="coerce")
    bad = series[numeric.isna()]
    if len(bad) and len(bad) / len(series) > _MAX_NON_NUMERIC_SHARE:
        raise DistributionDriftError(
            f"{len(bad)} of {len(series)} values in the {side} data are not numeric "
            f"(e.g. {str(bad.iloc[0])!r})."
        )
    # Infinity is not a measurement; it would also break the effect-size maths.
    return numeric.replace([np.inf, -np.inf], np.nan).dropna().to_numpy(dtype=float)


def detect_distribution_drift(
    baseline_values: Sequence[float] | pd.Series,
    current_values: Sequence[float] | pd.Series,
    *,
    column_name: str = "",
    alpha: float = DEFAULT_ALPHA,
    effect_size_threshold: float = DEFAULT_EFFECT_SIZE_THRESHOLD,
) -> DistributionDriftResult:
    """Compare two samples of a metric column's values with a two-sample
    KS test, gated by a practical effect-size threshold (ADR-0003).

    Null/NaN values are dropped from both samples before the test — a KS
    test compares numeric distributions and has no meaningful way to
    place a missing value on either empirical CDF. Nulls are already
    covered separately by null_drift; this module only ever looks at the
    non-null values that remain.

    Raises:
        DistributionDriftError: if `alpha` or `effect_size_threshold` is
            outside [0, 1], or if fewer than two non-null values remain
            in either sample after dropping nulls (ks_2samp needs at
            least that many to compute a meaningful statistic).
    """
    if not 0 <= alpha <= 1:
        raise DistributionDriftError(f"alpha must be between 0 and 1, got {alpha!r}")
    if not 0 <= effect_size_threshold <= 1:
        raise DistributionDriftError(
            f"effect_size_threshold must be between 0 and 1, got {effect_size_threshold!r}"
        )

    baseline_clean = _numeric_values(baseline_values, "baseline")
    current_clean = _numeric_values(current_values, "current")

    if len(baseline_clean) < 2 or len(current_clean) < 2:
        raise DistributionDriftError(
            "Need at least 2 non-null values in each sample to run a KS test; got "
            f"{len(baseline_clean)} (baseline) and {len(current_clean)} (current)."
        )

    ks_result = ks_2samp(baseline_clean, current_clean)

    return DistributionDriftResult(
        column_name=column_name,
        statistic=float(ks_result.statistic),
        pvalue=float(ks_result.pvalue),
        alpha=alpha,
        effect_size_threshold=effect_size_threshold,
        baseline_size=len(baseline_clean),
        current_size=len(current_clean),
    )


def detect_distribution_drift_for_columns(
    baseline_df: pd.DataFrame,
    current_df: pd.DataFrame,
    metric_columns: Sequence[str],
    *,
    alpha: float = DEFAULT_ALPHA,
    effect_size_threshold: float = DEFAULT_EFFECT_SIZE_THRESHOLD,
) -> dict[str, DistributionDriftResult]:
    """Run `detect_distribution_drift` for each of `metric_columns` present
    in both DataFrames.

    Unlike the other drift modules' `changes`-only results, this returns
    *every* checked column's result, not just the ones that drifted —
    each result carries its own statistic/p-value/significance detail
    that's worth seeing regardless of outcome (e.g. "checked and clearly
    fine" is different information from "not checked at all"), rather
    than a bare pass/fail list. A metric column missing from either
    DataFrame is silently skipped (schema_drift's concern, not this
    module's — the same convention cardinality_drift already uses).
    """
    results: dict[str, DistributionDriftResult] = {}
    for column in metric_columns:
        if column not in baseline_df.columns or column not in current_df.columns:
            continue
        results[column] = detect_distribution_drift(
            baseline_df[column],
            current_df[column],
            column_name=column,
            alpha=alpha,
            effect_size_threshold=effect_size_threshold,
        )
    return results
