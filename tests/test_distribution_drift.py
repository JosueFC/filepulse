"""Unit tests for app.core.drift.distribution_drift.

The key test here — test_large_dataset_with_trivial_shift_does_not_flag
— is what actually validates ADR-0003's effect-size guard: it proves a
large dataset with a real-but-tiny shift produces a statistically
significant KS test (p well below alpha) while the effect size (D) stays
comfortably below the practical threshold, so has_drift correctly comes
out False. Without that guard, this exact scenario is precisely what
would produce a meaningless drift alarm.

All random fixtures use a fixed numpy Generator seed for reproducibility
— see ADR-0003 for the simulation across 30 seeds that confirmed these
specific parameters are not a lucky one-off.
"""

import numpy as np
import pandas as pd
import pytest

from app.core.drift.distribution_drift import (
    DEFAULT_ALPHA,
    DEFAULT_EFFECT_SIZE_THRESHOLD,
    DistributionDriftError,
    detect_distribution_drift,
    detect_distribution_drift_for_columns,
)


@pytest.fixture
def rng():
    return np.random.default_rng(42)


# --- Core scenarios (per the Day 14 requirements) ---------------------


def test_identical_distributions_do_not_flag(rng):
    """The exact same sample compared against itself: D=0, p=1 exactly —
    the simplest possible "no drift" case."""
    values = rng.normal(loc=100, scale=15, size=500)

    result = detect_distribution_drift(values, values)

    assert result.statistic == pytest.approx(0.0)
    assert result.pvalue == pytest.approx(1.0)
    assert result.is_statistically_significant is False
    assert result.is_practically_significant is False
    assert result.has_drift is False


def test_clear_shift_flags_drift(rng):
    """A 2-standard-deviation mean shift at a moderate sample size — both
    obviously statistically and practically significant."""
    baseline = rng.normal(loc=100, scale=15, size=200)
    current = rng.normal(loc=130, scale=15, size=200)

    result = detect_distribution_drift(baseline, current)

    assert result.statistic > 0.3  # comfortably above the 0.1 threshold
    assert result.pvalue < 0.001
    assert result.is_statistically_significant is True
    assert result.is_practically_significant is True
    assert result.has_drift is True


def test_large_dataset_with_trivial_shift_does_not_flag(rng):
    """THE key test: proves the effect-size guard actually works.

    20,000 values per sample, means differing by ~5% of one standard
    deviation — at this sample size the KS test's p-value is reliably far
    below alpha (statistically significant: the samples genuinely aren't
    identically distributed), but the shift is trivial in practical terms.
    D stays well under the 0.1 effect-size threshold, so has_drift must be
    False despite the statistically significant p-value. If the guard
    were missing (has_drift = is_statistically_significant alone), this
    test would fail — that's the whole point of it.
    """
    baseline = rng.normal(loc=100, scale=15, size=20_000)
    current = rng.normal(loc=100.8, scale=15, size=20_000)  # trivial shift

    result = detect_distribution_drift(baseline, current)

    # First, confirm this scenario really would trigger a naive
    # p-value-only check — otherwise this test wouldn't be proving anything.
    assert result.is_statistically_significant is True
    assert result.pvalue < 0.05

    # Then confirm the effect-size guard correctly suppresses the flag.
    assert result.statistic < DEFAULT_EFFECT_SIZE_THRESHOLD
    assert result.is_practically_significant is False
    assert result.has_drift is False


# --- Boundary-adjacent checks on the two gates individually -------------


def test_statistically_significant_but_not_practically_significant_has_no_drift(rng):
    """Directly constructs the exact scenario has_drift is meant to
    suppress, independent of the large-sample-size mechanism above."""
    baseline = rng.normal(loc=100, scale=15, size=5000)
    current = rng.normal(loc=100.3, scale=15, size=5000)

    result = detect_distribution_drift(baseline, current, effect_size_threshold=0.5)

    # A very high effect-size threshold guarantees is_practically_significant
    # is False regardless of the actual (small) shift, isolating the guard.
    assert result.is_practically_significant is False
    assert result.has_drift is False


def test_practically_significant_but_not_statistically_significant_has_no_drift(rng):
    """The other direction: a real-looking effect size from a tiny sample
    can happen by chance alone — the significance gate exists to catch
    that. A very low alpha makes it easy to force this deterministically."""
    baseline = rng.normal(loc=100, scale=15, size=5)
    current = rng.normal(loc=108, scale=15, size=5)

    result = detect_distribution_drift(baseline, current, alpha=1e-9)

    assert result.is_statistically_significant is False
    assert result.has_drift is False


# --- Nulls --------------------------------------------------------------


def test_null_values_are_dropped_before_comparison():
    baseline = pd.Series([1.0, 2.0, None, 3.0, 4.0, 5.0])
    current = pd.Series([1.0, 2.0, 3.0, None, None, 4.0])

    result = detect_distribution_drift(baseline, current)

    assert result.baseline_size == 5
    assert result.current_size == 4


# --- Validation -----------------------------------------------------------


def test_too_few_values_raises_clear_error():
    with pytest.raises(DistributionDriftError, match="at least 2"):
        detect_distribution_drift([1.0], [1.0, 2.0])


def test_alpha_out_of_range_raises_clear_error():
    with pytest.raises(DistributionDriftError, match="alpha"):
        detect_distribution_drift([1.0, 2.0], [1.0, 2.0], alpha=1.5)


def test_effect_size_threshold_out_of_range_raises_clear_error():
    with pytest.raises(DistributionDriftError, match="effect_size_threshold"):
        detect_distribution_drift([1.0, 2.0], [1.0, 2.0], effect_size_threshold=-0.1)


def test_default_alpha_and_threshold_match_module_constants(rng):
    baseline = rng.normal(100, 15, 100)
    current = rng.normal(100, 15, 100)

    result = detect_distribution_drift(baseline, current)

    assert result.alpha == DEFAULT_ALPHA
    assert result.effect_size_threshold == DEFAULT_EFFECT_SIZE_THRESHOLD


# --- detect_distribution_drift_for_columns (DataFrame convenience) -----


def test_for_columns_checks_every_requested_metric_column(rng):
    baseline_df = pd.DataFrame(
        {
            "revenue": rng.normal(100, 15, 300),
            "units": rng.normal(10, 2, 300),
        }
    )
    current_df = pd.DataFrame(
        {
            "revenue": rng.normal(100, 15, 300),  # no real shift
            "units": rng.normal(20, 2, 300),  # big shift
        }
    )

    results = detect_distribution_drift_for_columns(baseline_df, current_df, ["revenue", "units"])

    assert set(results) == {"revenue", "units"}
    assert results["revenue"].has_drift is False
    assert results["units"].has_drift is True


def test_for_columns_returns_results_even_when_nothing_drifted(rng):
    """Unlike the other drift modules' changes-only lists, every checked
    column's result is returned, not just the drifted ones."""
    baseline_df = pd.DataFrame({"revenue": rng.normal(100, 15, 200)})
    current_df = pd.DataFrame({"revenue": rng.normal(100, 15, 200)})

    results = detect_distribution_drift_for_columns(baseline_df, current_df, ["revenue"])

    assert "revenue" in results
    assert results["revenue"].has_drift is False


def test_for_columns_skips_a_column_missing_from_one_dataframe(rng):
    baseline_df = pd.DataFrame(
        {"revenue": rng.normal(100, 15, 100), "units": rng.normal(10, 2, 100)}
    )
    current_df = pd.DataFrame({"revenue": rng.normal(100, 15, 100)})  # "units" dropped

    results = detect_distribution_drift_for_columns(baseline_df, current_df, ["revenue", "units"])

    assert set(results) == {"revenue"}
