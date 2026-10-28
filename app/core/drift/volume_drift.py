"""Volume drift: row count change between two profiling runs, past a
configurable percent threshold.

Compares `ProfileReport.row_count` between two reports. Like null_drift
(and unlike schema_drift), this is a "changed enough to flag" question,
not a binary one — row count is essentially never bit-for-bit identical
between two real ingestion runs, so the interesting question is whether it
moved by more than `threshold` as a fraction of the baseline.

Both a sudden increase (duplicate ingestion, an unexpected append) and a
sudden decrease (a broken upstream filter, partial data loss) are flagged
— the same bidirectional reasoning null_drift already documents for null
rate changes, applied here to row count.

Pure comparison logic — no DuckDB, no DataFrame access, no Streamlit
imports. See docs/adr/0001.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.errors import FilePulseError
from app.core.profiler import ProfileReport

DEFAULT_THRESHOLD = 0.1
_EPSILON = 1e-9  # same boundary tolerance as null_drift


class VolumeDriftError(FilePulseError):
    """Raised for invalid volume-drift inputs (e.g. a negative threshold)."""


@dataclass(frozen=True)
class VolumeDriftResult:
    """Row count comparison between baseline and current.

    `threshold` and `percent_change` are both fractions (0.1 = 10%), not
    percentages, matching the same convention null_drift and the
    null_rate_threshold rule already use for their own thresholds.
    """

    threshold: float
    baseline_row_count: int
    current_row_count: int

    @property
    def percent_change(self) -> float:
        """Signed fractional change from baseline to current.

        Positive means row count grew, negative means it shrank. If the
        baseline had zero rows, any nonzero current row count is treated
        as an infinite increase (there's no finite percentage that
        describes "went from nothing to something") — any finite
        threshold will always flag it, which is the correct behavior: a
        previously-empty file suddenly having rows is exactly the kind of
        thing volume drift should catch.
        """
        if self.baseline_row_count == 0:
            return 0.0 if self.current_row_count == 0 else float("inf")
        return (self.current_row_count - self.baseline_row_count) / self.baseline_row_count

    @property
    def has_drift(self) -> bool:
        """True if the row count moved by more than `threshold`, in
        either direction. The threshold itself is not a violation — only
        strictly exceeding it is (matches null_drift's own boundary
        convention, and the null_rate_threshold rule's `<=` == pass
        semantics, Day 8)."""
        return abs(self.percent_change) > self.threshold + _EPSILON


def detect_volume_drift(
    baseline: ProfileReport,
    current: ProfileReport,
    *,
    threshold: float = DEFAULT_THRESHOLD,
) -> VolumeDriftResult:
    """Compare `baseline` against `current` and report row-count drift.

    Unlike null_drift's threshold (a bounded 0-1 rate difference), volume
    percent change is unbounded above (row count can more than double),
    so only a lower bound is enforced.

    Raises:
        VolumeDriftError: if `threshold` is negative.
    """
    if threshold < 0:
        raise VolumeDriftError(f"threshold must not be negative, got {threshold!r}")

    return VolumeDriftResult(
        threshold=threshold,
        baseline_row_count=baseline.row_count,
        current_row_count=current.row_count,
    )
