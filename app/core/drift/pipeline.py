"""Run the whole drift suite with one call (Day 16).

`run_drift_checks(baseline_df, current_df, project)` profiles both
datasets, runs schema / null-rate / volume / cardinality / distribution
drift, explains metric movement with segment contribution, and returns
every outcome as a flat list of `DriftFinding`s — the same `Finding`
shape (app.core.findings) that rule results use, so the UI and any
future report treat both identically.

Conventions
-----------
* Each check emits one finding per drifted item (a column, a value set, a
  metric). A check that found nothing emits a single PASS finding so the
  report can say "checked, clean" rather than staying silent.
* A check that cannot apply (no dimension columns configured, no metric
  columns, ...) emits nothing — the same "only compare what is common"
  rule the individual modules already follow.
* Segment contribution runs only where it explains something: for each
  metric whose distribution drifted, or for every metric when row volume
  drifted. It never produces a PASS finding.
* Columns the project names but a dataset lacks are not an error here:
  that is exactly what schema drift reports.

Pure Python + SQL — no Streamlit imports. See docs/adr/0001.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

import duckdb
from pandas import DataFrame

from app.core.config import DatasetProject
from app.core.drift.cardinality_drift import (
    CardinalityDriftResult,
    detect_cardinality_drift_from_dataframes,
)
from app.core.drift.distribution_drift import (
    DEFAULT_ALPHA,
    DEFAULT_EFFECT_SIZE_THRESHOLD,
    DistributionDriftError,
    DistributionDriftResult,
    detect_distribution_drift,
)
from app.core.drift.null_drift import DEFAULT_THRESHOLD as DEFAULT_NULL_THRESHOLD
from app.core.drift.null_drift import NullDriftResult, detect_null_rate_drift
from app.core.drift.schema_drift import SchemaDriftResult, TypeChange, detect_schema_drift
from app.core.drift.segment_contribution import (
    SegmentContributionError,
    SegmentContributionResult,
    analyze_segment_contribution,
)
from app.core.drift.volume_drift import DEFAULT_THRESHOLD as DEFAULT_VOLUME_THRESHOLD
from app.core.drift.volume_drift import VolumeDriftResult, detect_volume_drift
from app.core.errors import FilePulseError
from app.core.findings import CheckStatus, Finding
from app.core.profiler import ProfileReport, profile_dataset


class DriftType(str, Enum):
    """Which drift check produced a finding."""

    SCHEMA = "schema"
    NULL_RATE = "null_rate"
    VOLUME = "volume"
    CARDINALITY = "cardinality"
    DISTRIBUTION = "distribution"
    SEGMENT_CONTRIBUTION = "segment_contribution"


@dataclass(frozen=True, kw_only=True)
class DriftFinding(Finding):
    """One outcome of one drift check.

    `finding_id` is stable and human-readable ("null_rate:region",
    "schema:removed:units") — the drift counterpart of `rule_id`.
    """

    finding_id: str
    drift_type: DriftType


@dataclass(frozen=True)
class DriftConfig:
    """Thresholds for the suite. Fractions are 0-1 (0.1 = 10%)."""

    null_rate_threshold: float = DEFAULT_NULL_THRESHOLD
    volume_threshold: float = DEFAULT_VOLUME_THRESHOLD
    alpha: float = DEFAULT_ALPHA
    effect_size_threshold: float = DEFAULT_EFFECT_SIZE_THRESHOLD


def run_drift_checks(
    baseline_df: DataFrame,
    current_df: DataFrame,
    project: DatasetProject,
    config: DriftConfig | None = None,
) -> list[DriftFinding]:
    """Run the full drift suite and return all findings, in a fixed order:
    schema, null-rate, volume, cardinality, distribution, then segment
    contribution.

    Raises the individual checks' own errors (e.g. NullDriftError) for an
    invalid threshold in `config`.
    """
    config = config or DriftConfig()

    baseline_profile = _profile_tolerantly(baseline_df, project)
    current_profile = _profile_tolerantly(current_df, project)

    dimensions = _common(project.dimension_columns, baseline_df, current_df)
    metrics = _common(project.metric_columns, baseline_df, current_df)

    schema = detect_schema_drift(baseline_profile, current_profile)
    nulls = detect_null_rate_drift(
        baseline_profile, current_profile, threshold=config.null_rate_threshold
    )
    volume = detect_volume_drift(
        baseline_profile, current_profile, threshold=config.volume_threshold
    )

    findings: list[DriftFinding] = []
    findings += _schema_findings(schema, baseline_profile, current_profile)
    findings += _null_findings(nulls)
    findings += _volume_findings(volume)

    # The checks below read the data itself, so a surprise in the data (an
    # unexpected type, an engine error) is possible. One failing check must
    # not abort the whole suite: it becomes a WARNING saying what could not
    # be checked (review finding H-4). The profile-based checks above only do
    # arithmetic on already-validated profiles and are left to raise on bad
    # thresholds, which is a caller error rather than a data problem.
    if dimensions:
        findings += _guarded(
            DriftType.CARDINALITY,
            "cardinality",
            lambda: _cardinality_findings(
                detect_cardinality_drift_from_dataframes(baseline_df, current_df, dimensions)
            ),
        )

    distribution_findings, drifted_metrics = _guarded_distribution(
        baseline_df, current_df, metrics, config
    )
    findings += distribution_findings

    if dimensions:
        explain = list(metrics) if volume.has_drift else drifted_metrics
        for metric in explain:
            findings += _guarded(
                DriftType.SEGMENT_CONTRIBUTION,
                f"segment contribution for '{metric}'",
                lambda metric=metric: _contribution_findings(
                    baseline_df, current_df, [metric], dimensions
                ),
            )

    return findings


# --- helpers ---------------------------------------------------------------


_RECOVERABLE = (FilePulseError, duckdb.Error, ValueError, TypeError)


def _guarded(drift_type: DriftType, label: str, run) -> list[DriftFinding]:
    """Run one check; if it fails on this data, report that as a finding."""
    try:
        return run()
    except _RECOVERABLE as exc:
        return [_could_not_run(drift_type, label, exc)]


def _could_not_run(drift_type: DriftType, label: str, exc: Exception) -> DriftFinding:
    return DriftFinding(
        finding_id=f"{drift_type.value}::error:{label}",
        drift_type=drift_type,
        status=CheckStatus.WARNING,
        explanation=f"Could not run the {label} check: {exc}",
    )


def _guarded_distribution(baseline_df, current_df, metrics, config):
    try:
        return _distribution_findings(baseline_df, current_df, metrics, config)
    except _RECOVERABLE as exc:
        return [_could_not_run(DriftType.DISTRIBUTION, "distribution", exc)], []


def _common(columns: Sequence[str], baseline_df: DataFrame, current_df: DataFrame) -> list[str]:
    return [c for c in columns if c in baseline_df.columns and c in current_df.columns]


def _profile_tolerantly(df: DataFrame, project: DatasetProject) -> ProfileReport:
    """Profile `df` even if it lacks some columns the project names.

    profile_dataset insists every project column exists. For drift that is
    too strict: a baseline missing a column is a *finding*, not a crash.
    So the project is narrowed to the columns `df` has; if the primary key
    or date column is among the missing, the first available column stands
    in for it. Those two only feed duplicate/date statistics, which drift
    never reads — the per-column stats and inferred types it does use are
    always computed for every column.
    """
    available = list(df.columns)
    fallback = available[0]
    narrowed = DatasetProject(
        name=project.name,
        primary_key=project.primary_key if project.primary_key in available else fallback,
        date_column=project.date_column if project.date_column in available else fallback,
        dimension_columns=tuple(c for c in project.dimension_columns if c in available),
        metric_columns=tuple(c for c in project.metric_columns if c in available),
    )
    return profile_dataset(df, narrowed)


def _pass(drift_type: DriftType, explanation: str) -> DriftFinding:
    return DriftFinding(
        finding_id=f"{drift_type.value}::pass",
        drift_type=drift_type,
        status=CheckStatus.PASS,
        explanation=explanation,
    )


_NUMERIC_TYPES = frozenset({"integer", "float"})


def _type_change_status(
    change: TypeChange, baseline: ProfileReport, current: ProfileReport
) -> CheckStatus:
    """FAIL only for a type change that can break something downstream.

    The inferred type describes this file's *values*, not a contract, so two
    common flips are benign (review finding M-8): integer <-> float (one
    value gained cents), and a column that was entirely empty on either side
    (its type could not really be known). Those are WARNINGs. Anything else,
    such as a number turning into text, stays FAIL.
    """
    if {change.baseline_type, change.current_type} <= _NUMERIC_TYPES:
        return CheckStatus.WARNING
    for report in (baseline, current):
        profile = next((c for c in report.columns if c.name == change.column_name), None)
        if profile is not None and profile.null_rate >= 1.0:
            return CheckStatus.WARNING
    return CheckStatus.FAIL


def _schema_findings(
    result: SchemaDriftResult, baseline: ProfileReport, current: ProfileReport
) -> list[DriftFinding]:
    if not result.has_drift:
        return [_pass(DriftType.SCHEMA, f"Schema unchanged ({current.column_count} columns).")]
    findings = [
        DriftFinding(
            finding_id=f"schema:added:{name}",
            drift_type=DriftType.SCHEMA,
            status=CheckStatus.WARNING,
            explanation=f"Column '{name}' is new in the current data.",
            observed_value="present",
            expected_value="absent",
            column_name=name,
        )
        for name in result.added_columns
    ]
    findings += [
        DriftFinding(
            finding_id=f"schema:removed:{name}",
            drift_type=DriftType.SCHEMA,
            status=CheckStatus.FAIL,
            explanation=f"Column '{name}' is missing from the current data.",
            observed_value="absent",
            expected_value="present",
            column_name=name,
        )
        for name in result.removed_columns
    ]
    findings += [
        DriftFinding(
            finding_id=f"schema:type:{change.column_name}",
            drift_type=DriftType.SCHEMA,
            status=_type_change_status(change, baseline, current),
            explanation=(
                f"Column '{change.column_name}' changed type from "
                f"{change.baseline_type} to {change.current_type}."
            ),
            observed_value=change.current_type,
            expected_value=change.baseline_type,
            column_name=change.column_name,
        )
        for change in result.type_changes
    ]
    return findings


def _null_findings(result: NullDriftResult) -> list[DriftFinding]:
    if not result.has_drift:
        return [_pass(DriftType.NULL_RATE, "No column's null rate moved beyond the threshold.")]
    return [
        DriftFinding(
            finding_id=f"null_rate:{c.column_name}",
            drift_type=DriftType.NULL_RATE,
            status=CheckStatus.WARNING,
            explanation=(
                f"Null rate of '{c.column_name}' "
                f"{'rose' if c.delta > 0 else 'fell'} from {c.baseline_null_rate:.1%} "
                f"to {c.current_null_rate:.1%} ({c.delta * 100:+.1f} points)."
            ),
            observed_value=f"{c.current_null_rate:.1%}",
            expected_value=f"{c.baseline_null_rate:.1%} (±{result.threshold * 100:.1f} points)",
            column_name=c.column_name,
        )
        for c in result.changes
    ]


def _volume_findings(result: VolumeDriftResult) -> list[DriftFinding]:
    change = result.percent_change
    change_text = "from an empty baseline" if change == float("inf") else f"{change:+.1%}"
    drifted = result.has_drift
    return [
        DriftFinding(
            finding_id="volume:row_count",
            drift_type=DriftType.VOLUME,
            status=CheckStatus.WARNING if drifted else CheckStatus.PASS,
            explanation=(
                f"Row count went from {result.baseline_row_count:,} to "
                f"{result.current_row_count:,} ({change_text}), "
                f"{'beyond' if drifted else 'within'} the ±{result.threshold:.1%} threshold."
            ),
            observed_value=f"{result.current_row_count:,} rows",
            expected_value=(f"{result.baseline_row_count:,} rows (±{result.threshold:.1%})"),
        )
    ]


_MAX_LISTED_VALUES = 10


def _listed(values: tuple[str, ...]) -> str:
    """At most the first few values, with a count of the rest: an ID-like
    column used as a dimension would otherwise put thousands of values (tens
    of thousands of characters) into one banner (review finding L-3)."""
    shown = ", ".join(values[:_MAX_LISTED_VALUES])
    hidden = len(values) - _MAX_LISTED_VALUES
    return f"{shown} and {hidden} more" if hidden > 0 else shown


def _cardinality_findings(result: CardinalityDriftResult) -> list[DriftFinding]:
    if not result.has_drift:
        return [_pass(DriftType.CARDINALITY, "Dimension columns have the same set of values.")]
    findings = []
    for c in result.changes:
        parts = []
        if c.new_values:
            parts.append(f"new: {_listed(c.new_values)}")
        if c.disappeared_values:
            parts.append(f"disappeared: {_listed(c.disappeared_values)}")
        findings.append(
            DriftFinding(
                finding_id=f"cardinality:{c.column_name}",
                drift_type=DriftType.CARDINALITY,
                status=CheckStatus.WARNING,
                explanation=f"Values of '{c.column_name}' changed — {'; '.join(parts)}.",
                observed_value=f"+{len(c.new_values)} new, -{len(c.disappeared_values)} gone",
                expected_value="same set of values",
                column_name=c.column_name,
            )
        )
    return findings


def _distribution_findings(
    baseline_df: DataFrame,
    current_df: DataFrame,
    metrics: Sequence[str],
    config: DriftConfig,
) -> tuple[list[DriftFinding], list[str]]:
    """Per-metric KS drift. Returns (findings, names of drifted metrics).

    Calls `detect_distribution_drift` per column (not the *_for_columns
    helper) so one metric with too few values becomes a finding about that
    metric instead of aborting the whole suite.
    """
    if not metrics:
        return [], []
    findings: list[DriftFinding] = []
    drifted: list[str] = []
    for column in metrics:
        try:
            result = detect_distribution_drift(
                baseline_df[column],
                current_df[column],
                column_name=column,
                alpha=config.alpha,
                effect_size_threshold=config.effect_size_threshold,
            )
        except DistributionDriftError as exc:
            findings.append(
                DriftFinding(
                    finding_id=f"distribution:{column}",
                    drift_type=DriftType.DISTRIBUTION,
                    status=CheckStatus.WARNING,
                    explanation=f"Could not test the distribution of '{column}': {exc}",
                    column_name=column,
                )
            )
            continue
        if result.has_drift:
            drifted.append(column)
            findings.append(_distribution_drift_finding(result))
    if not drifted and not findings:
        findings.append(
            _pass(DriftType.DISTRIBUTION, f"{len(metrics)} metric column(s) checked; none drifted.")
        )
    return findings, drifted


def _distribution_drift_finding(result: DistributionDriftResult) -> DriftFinding:
    return DriftFinding(
        finding_id=f"distribution:{result.column_name}",
        drift_type=DriftType.DISTRIBUTION,
        status=CheckStatus.WARNING,
        explanation=(
            f"Distribution of '{result.column_name}' shifted "
            f"(KS statistic {result.statistic:.3f}, p={result.pvalue:.3g}; "
            f"n={result.baseline_size:,} vs {result.current_size:,})."
        ),
        observed_value=f"KS {result.statistic:.3f}",
        expected_value=f"KS <= {result.effect_size_threshold:.3f} or p >= {result.alpha}",
        column_name=result.column_name,
    )


def _segment_label(segment: tuple[tuple[str, str | None], ...]) -> str:
    # A missing value reads as "(blank)", not Python's "None".
    return ", ".join(f"{dim}={'(blank)' if value is None else value}" for dim, value in segment)


def _contribution_findings(
    baseline_df: DataFrame,
    current_df: DataFrame,
    metrics: Sequence[str],
    dimensions: Sequence[str],
) -> list[DriftFinding]:
    findings: list[DriftFinding] = []
    for metric in metrics:
        try:
            result = analyze_segment_contribution(baseline_df, current_df, metric, dimensions)
        except SegmentContributionError:
            continue  # not a numeric metric; distribution drift reports that
        if result.gross_movement > 0:
            findings.append(_contribution_finding(result))
    return findings


def _segment_change_list(result: SegmentContributionResult, count: int = 2) -> str:
    movers = sorted(result.segments, key=lambda s: -abs(s.change))[:count]
    return ", ".join(f"{_segment_label(m.segment)} ({m.change:+,.2f})" for m in movers)


def _growth_text(segment) -> str:
    pct = segment.change_pct
    return "new segment" if pct is None else f"{pct:+.1%}"


def _trend_adjustment(result: SegmentContributionResult, top) -> str:
    """Second sentence: separate "big" from "unusual".

    The raw share says where the change *happened*; a large segment can top
    it just by moving with the total. This sentence names the segment whose
    movement differs most from the overall trend (its "excess" change), so a
    reader is not told a segment is to blame when it simply grew in step with
    everything else (review finding F4).
    """
    overall = result.overall_change_pct
    driver = result.top_excess_segment
    if overall is None or driver is None:
        return ""
    driver_text = (
        f"{_segment_label(driver.segment)} ({_growth_text(driver)}, "
        f"{driver.excess_change:+,.2f} beyond its proportional share)"
    )
    top_is_in_step = abs(top.excess_change) <= 0.1 * abs(top.change)
    if top_is_in_step and driver.segment != top.segment:
        return (
            f" {_segment_label(top.segment)} is moving in line with the overall trend "
            f"({_growth_text(top)} vs {overall:+.1%}); the most unusual mover is {driver_text}."
        )
    return f" Adjusted for the overall trend ({overall:+.1%}), the most unusual mover is {driver_text}."


def _contribution_finding(result: SegmentContributionResult) -> DriftFinding:
    top = result.top_segment
    metric = result.metric_column

    if result.is_redistribution:
        # Net change is tiny next to the movement underneath it: quoting
        # "X% of the change" would be meaningless, so describe the movement.
        return DriftFinding(
            finding_id=f"segment_contribution:{metric}",
            drift_type=DriftType.SEGMENT_CONTRIBUTION,
            status=CheckStatus.WARNING,
            explanation=(
                f"{metric} was redistributed between segments with almost no net change "
                f"({result.total_change:+,.2f}); biggest movers: "
                f"{_segment_change_list(result)}."
            ),
            observed_value=f"gross movement {result.gross_movement:,.2f}",
            expected_value=f"total change {result.total_change:+,.2f}",
            column_name=metric,
        )

    direction = "increase" if result.total_change > 0 else "decline"
    pct = f"{abs(top.contribution_pct):.0%}"
    label = _segment_label(top.segment)
    if top.contribution_pct >= 0:
        explanation = (
            f"{pct} of the {direction} in {metric} "
            f"({result.total_baseline:,.2f} → {result.total_current:,.2f}) came from {label}."
        )
    else:
        # The biggest-moving segment went *against* the overall change.
        explanation = (
            f"{label} moved against the overall {direction} in {metric} "
            f"({top.change:+,.2f}), offsetting {pct} of it."
        )
    explanation += _trend_adjustment(result, top)
    return DriftFinding(
        finding_id=f"segment_contribution:{metric}",
        drift_type=DriftType.SEGMENT_CONTRIBUTION,
        status=CheckStatus.WARNING,
        explanation=explanation,
        observed_value=f"{top.contribution_pct:+.1%} ({top.change:+,.2f})",
        expected_value=f"total change {result.total_change:+,.2f}",
        column_name=metric,
    )
