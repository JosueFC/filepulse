"""Null-rate drift: columns whose null rate shifted more than a
configurable threshold between two profiling runs.

Compares two `ProfileReport`s (see app.core.profiler) using each column's
`ColumnProfile.null_rate`. Unlike schema drift, "changed" isn't binary
here — every column's null rate is almost always at least slightly
different run to run, so the interesting question is "changed *enough to
flag*," not "changed at all." That's the `threshold` parameter: a column
is only reported if the absolute difference between its baseline and
current null rate exceeds it.

`threshold` uses the same 0–1 fraction convention as the `null_rate_threshold`
rule type (see app.core.rules.schema) — 0.05 means "flag if the null rate
moved by more than 5 percentage points," in either direction. A sudden drop
in null rate can be as worth flagging as a rise (e.g. nulls silently
backfilled with a placeholder value upstream), so this compares absolute
distance rather than only increases.

Only columns present in *both* reports are compared — a column that was
added or removed is schema_drift's concern, not this module's; comparing
"is this column's null rate different" doesn't mean anything for a column
that doesn't exist on one side.

Pure comparison logic — no DuckDB, no DataFrame access, no Streamlit
imports. See docs/adr/0001.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.errors import FilePulseError
from app.core.profiler import ProfileReport

DEFAULT_THRESHOLD = 0.1

# Rates are floats, so a move of exactly 10 points can compute as
# 0.10000000000000003 (30% -> 40%) or 0.09999999999999998 (20% -> 30%).
# Without a tolerance "exactly at the threshold is not flagged" held for
# some base rates and not others (review finding M-1).
_EPSILON = 1e-9


class NullDriftError(FilePulseError):
    """Raised for invalid null-drift inputs (e.g. an out-of-range threshold)."""


@dataclass(frozen=True)
class NullRateChange:
    """A single column whose null rate moved more than the threshold."""

    column_name: str
    baseline_null_rate: float
    current_null_rate: float

    @property
    def delta(self) -> float:
        """Signed change: positive means the null rate increased."""
        return self.current_null_rate - self.baseline_null_rate


@dataclass(frozen=True)
class NullDriftResult:
    """Which columns' null rates moved more than `threshold`.

    `changes` only contains columns that actually exceeded the threshold
    — a column whose null rate barely moved (or didn't move at all) is
    simply absent from this list, not present with a "no drift" marker.
    Sorted by column name for deterministic, diffable output.
    """

    threshold: float
    changes: tuple[NullRateChange, ...]

    @property
    def has_drift(self) -> bool:
        return bool(self.changes)


def detect_null_rate_drift(
    baseline: ProfileReport,
    current: ProfileReport,
    *,
    threshold: float = DEFAULT_THRESHOLD,
) -> NullDriftResult:
    """Compare `baseline` against `current` and report null-rate drift.

    Raises:
        NullDriftError: if `threshold` is not between 0 and 1 inclusive.
    """
    if not 0 <= threshold <= 1:
        raise NullDriftError(f"threshold must be between 0 and 1, got {threshold!r}")

    baseline_by_name = {c.name: c for c in baseline.columns}
    current_by_name = {c.name: c for c in current.columns}
    common_columns = sorted(set(baseline_by_name) & set(current_by_name))

    changes = []
    for name in common_columns:
        baseline_rate = baseline_by_name[name].null_rate
        current_rate = current_by_name[name].null_rate
        if abs(current_rate - baseline_rate) > threshold + _EPSILON:
            changes.append(
                NullRateChange(
                    column_name=name,
                    baseline_null_rate=baseline_rate,
                    current_null_rate=current_rate,
                )
            )

    return NullDriftResult(threshold=threshold, changes=tuple(changes))
