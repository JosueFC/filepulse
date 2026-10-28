"""The unified report: one Pass / Warning / Fail overview built from the
profiler summary, the rule results and the drift findings.

This module only *assembles* - it decides the overall verdict, orders items
worst-first, and words the headline in plain language for a reader who is not
a data engineer. It does not render anything: the Streamlit view
(app/ui/report.py) and the HTML export (Day 21) both consume the same
`Report`, so the two can never disagree about what the report says.

Pure Python - no Streamlit imports. See docs/adr/0001.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.core.drift.pipeline import DriftFinding, DriftType
from app.core.findings import CheckStatus, Finding, format_detail
from app.core.profiler import ProfileReport
from app.core.rules.result import RuleResult
from app.core.rules.schema import RuleType

RULE_TYPE_LABELS: dict[RuleType, str] = {
    RuleType.UNIQUENESS: "Uniqueness",
    RuleType.NOT_NULL: "Not null",
    RuleType.MIN_VALUE: "Minimum value",
    RuleType.MAX_DATE_AGE: "Maximum date age",
    RuleType.NULL_RATE_THRESHOLD: "Null rate threshold",
    RuleType.COLUMN_PRESENCE: "Column presence",
    RuleType.EXPECTED_DATA_TYPE: "Expected data type",
    RuleType.ROW_COUNT_RANGE: "Row count range",
}

DRIFT_TYPE_LABELS: dict[DriftType, str] = {
    DriftType.SCHEMA: "Schema",
    DriftType.NULL_RATE: "Null rate",
    DriftType.VOLUME: "Volume",
    DriftType.CARDINALITY: "Cardinality",
    DriftType.DISTRIBUTION: "Distribution",
    DriftType.SEGMENT_CONTRIBUTION: "Segment contribution",
}

_ORDER = {CheckStatus.FAIL: 0, CheckStatus.WARNING: 1, CheckStatus.PASS: 2}


@dataclass(frozen=True)
class ReportItem:
    """One check, ready to display."""

    title: str  # short label, e.g. "Not null: customer_id"
    status: CheckStatus
    explanation: str  # the plain-language sentence
    details: str = ""  # technical "observed / expected" text, shown on demand


@dataclass(frozen=True)
class ReportSection:
    key: str  # "rules" | "drift"
    title: str
    ran: bool
    not_run_message: str
    summary: str  # one plain-language line about this section
    items: tuple[ReportItem, ...]  # worst first

    @property
    def attention(self) -> tuple[ReportItem, ...]:
        return tuple(i for i in self.items if i.status != CheckStatus.PASS)

    @property
    def passed(self) -> tuple[ReportItem, ...]:
        return tuple(i for i in self.items if i.status == CheckStatus.PASS)


@dataclass(frozen=True)
class Report:
    dataset_name: str
    overall_status: CheckStatus | None  # None: no check has been run yet
    headline: str
    failures: int
    warnings: int
    passes: int
    overview: tuple[tuple[str, str], ...]  # (label, value) facts about the file
    sections: tuple[ReportSection, ...]

    @property
    def total_checks(self) -> int:
        return self.failures + self.warnings + self.passes


def _title(label: str, finding: Finding) -> str:
    return f"{label}: {finding.column_name}" if finding.column_name else label


def _sorted(items: list[ReportItem]) -> tuple[ReportItem, ...]:
    # sorted() is stable: within a status the checks keep the suite's own order.
    return tuple(sorted(items, key=lambda i: _ORDER[i.status]))


def _rule_item(result: RuleResult) -> ReportItem:
    label = RULE_TYPE_LABELS.get(result.rule_type, "Rule") if result.rule_type else "Rule"
    details = [format_detail(result)] if format_detail(result) else []
    if result.offending_row_count is not None:
        details.append(f"{result.offending_row_count} offending row(s)")
    return ReportItem(
        title=_title(label, result),
        status=result.status,
        explanation=result.explanation,
        details="; ".join(details),
    )


def _drift_item(finding: DriftFinding) -> ReportItem:
    return ReportItem(
        title=_title(DRIFT_TYPE_LABELS[finding.drift_type], finding),
        status=finding.status,
        explanation=finding.explanation,
        details=format_detail(finding),
    )


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _section_summary(items: Sequence[ReportItem], clean: str, subject: str) -> str:
    fails = sum(1 for i in items if i.status == CheckStatus.FAIL)
    warns = sum(1 for i in items if i.status == CheckStatus.WARNING)
    if not fails and not warns:
        return clean
    parts = []
    if fails:
        parts.append(_plural(fails, "serious problem"))
    if warns:
        parts.append(_plural(warns, "thing") + " worth a look")
    return f"{subject}: " + " and ".join(parts) + "."


def _overview(profile: ProfileReport | None) -> tuple[tuple[str, str], ...]:
    if profile is None:
        return ()
    rows = [("Rows", f"{profile.row_count:,}"), ("Columns", str(profile.column_count))]
    if profile.date_min or profile.date_max:
        rows.append(("Dates covered", f"{profile.date_min or '?'} to {profile.date_max or '?'}"))
    if profile.primary_key_duplicate_group_count:
        rows.append(
            (
                "Repeated key values",
                f"{profile.primary_key_duplicate_group_count} "
                f"({profile.primary_key_duplicate_row_count} rows)",
            )
        )
    empty = [c for c in profile.columns if c.null_count == profile.row_count and profile.row_count]
    if empty:
        rows.append(("Completely empty columns", ", ".join(c.name for c in empty)))
    return tuple(rows)


def _headline(status: CheckStatus | None, fails: int, warns: int, total: int) -> str:
    if status is None:
        return "No checks have been run yet."
    if status == CheckStatus.PASS:
        return f"No problems found. All {_plural(total, 'check')} passed."
    if status == CheckStatus.FAIL:
        extra = f" and {_plural(warns, 'warning')}" if warns else ""
        return (
            f"Needs attention: {_plural(fails, 'problem')}{extra} found "
            f"in {_plural(total, 'check')}."
        )
    return f"Mostly fine, but {_plural(warns, 'thing')} look unusual " f"({total} checks run)."


def build_report(
    dataset_name: str,
    profile: ProfileReport | None,
    rule_results: Sequence[RuleResult] | None,
    drift_findings: Sequence[DriftFinding] | None,
) -> Report:
    """Assemble the report. A section whose checks were never run (`None`) is
    kept and marked as not run, so the reader is told rather than left to
    assume it passed. An empty list means "ran, nothing to report"."""
    rule_items = [_rule_item(r) for r in rule_results] if rule_results is not None else []
    drift_items = [_drift_item(f) for f in drift_findings] if drift_findings is not None else []

    sections = (
        ReportSection(
            key="rules",
            title="Data quality checks",
            ran=rule_results is not None,
            not_run_message="The data quality rules have not been run on this file yet.",
            summary=_section_summary(rule_items, "Every rule passed.", "Rules"),
            items=_sorted(rule_items),
        ),
        ReportSection(
            key="drift",
            title="Changes since the baseline",
            ran=drift_findings is not None,
            not_run_message="No baseline file has been compared yet.",
            summary=_section_summary(
                drift_items, "Nothing meaningful changed against the baseline.", "Changes"
            ),
            items=_sorted(drift_items),
        ),
    )

    everything = rule_items + drift_items
    fails = sum(1 for i in everything if i.status == CheckStatus.FAIL)
    warns = sum(1 for i in everything if i.status == CheckStatus.WARNING)
    passes = len(everything) - fails - warns
    if not everything:
        overall = None
    elif fails:
        overall = CheckStatus.FAIL
    elif warns:
        overall = CheckStatus.WARNING
    else:
        overall = CheckStatus.PASS

    return Report(
        dataset_name=dataset_name,
        overall_status=overall,
        headline=_headline(overall, fails, warns, len(everything)),
        failures=fails,
        warnings=warns,
        passes=passes,
        overview=_overview(profile),
        sections=sections,
    )
