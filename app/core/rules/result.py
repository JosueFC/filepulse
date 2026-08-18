"""The shape of a rule evaluation outcome: RuleResult and RuleStatus.

Split out from engine.py (Day 10) because this is meant to be a stable,
shared data contract, not just an engine-internal detail. Both the
Streamlit UI and — later — a report exporter are expected to consume
RuleResult directly, so it gets its own module rather than being defined
alongside the SQL-building/dispatch logic that produces it.

Pure Python — no Streamlit imports. See docs/adr/0001.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from app.core.rules.schema import RuleSeverity, RuleType


class RuleStatus(str, Enum):
    """The outcome of evaluating one rule against a dataset."""

    PASS = "pass"
    WARNING = "warning"
    FAIL = "fail"


@dataclass(frozen=True)
class RuleResult:
    """The outcome of evaluating one RuleDefinition against a dataset.

    `rule_id`, `status`, `explanation`, `offending_row_count`,
    `observed_value`, and `expected_value` are the core fields any
    consumer (UI, report exporter, ...) can rely on being present and
    consistently shaped across every rule type — that consistency is the
    whole point of formalizing this as one dataclass rather than letting
    each rule type's interpreter hand back an ad-hoc shape.

    `observed_value`/`expected_value` are always plain strings (already
    formatted — "33.3%", "2024-01-19 (942 day(s) old)", "integer") rather
    than raw numbers, specifically so a report exporter can display them
    directly without needing to know each rule type's own formatting
    rules. `offending_row_count` is `None` for rule types that aren't
    fundamentally row-counting checks (`max_date_age`, `expected_data_type`,
    `row_count_range`, `column_presence`) — "where applicable," per the
    field's original intent.

    `rule_type`, `column_name`, and `severity` are carried through too:
    cheap to keep, and useful for grouping/filtering/labeling results
    without a separate lookup back into the original RuleDefinition.
    """

    rule_id: str
    status: RuleStatus
    explanation: str
    offending_row_count: int | None = None
    observed_value: str | None = None
    expected_value: str | None = None
    rule_type: RuleType | None = None
    column_name: str | None = None
    severity: RuleSeverity | None = None
