"""Shared result shape for every check FilePulse runs (Day 16).

Rules (Day 7-10) and drift checks (Day 12-16) answer different questions
— "does this dataset satisfy a rule?" vs. "how does this dataset differ
from a baseline?" — but they report the same *kind* of thing: a verdict
(pass / warning / fail), a human explanation, and an observed-vs-expected
pair for display. Before Day 16 only rules had that shape (RuleResult).
Rather than copy it for drift, the common part lives here once as
`Finding`; `RuleResult` and `DriftFinding` each subclass it and add only
what is specific to them. Anything that renders or exports results (UI,
future report exporter) can accept a `Finding` and work for both.

Pure Python — no Streamlit imports. See docs/adr/0001.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class CheckStatus(str, Enum):
    """The verdict of one check (a rule evaluation or a drift check)."""

    PASS = "pass"
    WARNING = "warning"
    FAIL = "fail"


@dataclass(frozen=True, kw_only=True)
class Finding:
    """Fields every check result carries, whatever produced it.

    `observed_value`/`expected_value` are plain, already-formatted strings
    ("33.3%", "integer") so a consumer can display them without knowing
    each check's formatting rules. All fields are keyword-only so
    subclasses can add required fields without dataclass default-ordering
    problems.
    """

    status: CheckStatus
    explanation: str
    observed_value: str | None = None
    expected_value: str | None = None
    column_name: str | None = None


def format_detail(finding: Finding) -> str:
    """One-line "observed: X, expected: Y" text, or "" if either is absent.

    Lives next to the shape (not in the UI) so every consumer formats the
    pair identically.
    """
    if finding.observed_value is not None and finding.expected_value is not None:
        return f"observed: {finding.observed_value}, expected: {finding.expected_value}"
    return ""
