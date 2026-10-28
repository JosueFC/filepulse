"""Tests for app.core.report: verdict, ordering, wording, and what happens
when a part of the report has not been run."""

from app.core.drift.pipeline import DriftFinding, DriftType
from app.core.findings import CheckStatus
from app.core.profiler import ColumnProfile, ProfileReport
from app.core.report import build_report
from app.core.rules.result import RuleResult
from app.core.rules.schema import RuleSeverity, RuleType


def _rule(status, column="order_id", rule_type=RuleType.UNIQUENESS, rows=None, obs="3", exp="0"):
    return RuleResult(
        rule_id=f"{rule_type.value}__{column}",
        status=status,
        explanation=f"{column} explanation {status.value}",
        observed_value=obs,
        expected_value=exp,
        column_name=column,
        offending_row_count=rows,
        rule_type=rule_type,
        severity=RuleSeverity.ERROR,
    )


def _drift(status, drift_type=DriftType.VOLUME, column=None):
    return DriftFinding(
        finding_id=f"{drift_type.value}:x",
        drift_type=drift_type,
        status=status,
        explanation=f"{drift_type.value} {status.value}",
        observed_value="4",
        expected_value="8",
        column_name=column,
    )


def _profile(rows=100):
    return ProfileReport(
        row_count=rows,
        column_count=2,
        columns=(
            ColumnProfile("a", 0, 0.0, 5, "integer"),
            ColumnProfile("b", rows, 1.0, 0, "string"),
        ),
        metric_summaries=(),
        primary_key_duplicate_group_count=2,
        primary_key_duplicate_row_count=4,
        date_min="2024-01-01",
        date_max="2024-01-31",
        date_unparseable_count=0,
        sql_statements={},
    )


def test_nothing_run_says_so():
    report = build_report("Orders", None, None, None)

    assert report.overall_status is None
    assert report.headline == "No checks have been run yet."
    assert all(not s.ran for s in report.sections)
    assert report.total_checks == 0


def test_overall_status_is_the_worst_of_everything():
    rules = [_rule(CheckStatus.PASS)]
    drift = [_drift(CheckStatus.WARNING)]
    assert build_report("O", None, rules, drift).overall_status == CheckStatus.WARNING

    drift.append(_drift(CheckStatus.FAIL, DriftType.SCHEMA))
    assert build_report("O", None, rules, drift).overall_status == CheckStatus.FAIL

    assert build_report("O", None, rules, []).overall_status == CheckStatus.PASS


def test_headline_counts_and_plain_wording():
    report = build_report(
        "O",
        None,
        [_rule(CheckStatus.FAIL), _rule(CheckStatus.PASS, "region")],
        [_drift(CheckStatus.WARNING), _drift(CheckStatus.WARNING, DriftType.CARDINALITY)],
    )

    assert (report.failures, report.warnings, report.passes) == (1, 2, 1)
    assert report.headline == "Needs attention: 1 problem and 2 warnings found in 4 checks."


def test_clean_headline():
    report = build_report("O", None, [_rule(CheckStatus.PASS)], [_drift(CheckStatus.PASS)])

    assert report.headline == "No problems found. All 2 checks passed."


def test_items_are_ordered_worst_first_and_keep_suite_order_within_a_status():
    rules = [
        _rule(CheckStatus.PASS, "a"),
        _rule(CheckStatus.FAIL, "b"),
        _rule(CheckStatus.WARNING, "c"),
        _rule(CheckStatus.FAIL, "d"),
    ]

    section = build_report("O", None, rules, None).sections[0]

    assert [i.title.split(": ")[1] for i in section.items] == ["b", "d", "c", "a"]
    assert [i.status for i in section.attention] == [
        CheckStatus.FAIL,
        CheckStatus.FAIL,
        CheckStatus.WARNING,
    ]
    assert len(section.passed) == 1


def test_sections_not_run_are_kept_and_flagged_not_dropped():
    report = build_report("O", None, [_rule(CheckStatus.PASS)], None)
    rules, drift = report.sections

    assert rules.ran and not drift.ran
    assert "baseline" in drift.not_run_message.lower()
    # A not-run section must not count as "passed".
    assert report.total_checks == 1


def test_item_details_hold_the_technical_numbers():
    item = build_report("O", None, [_rule(CheckStatus.FAIL, rows=3)], None).sections[0].items[0]

    assert item.title == "Uniqueness: order_id"
    assert item.details == "observed: 3, expected: 0; 3 offending row(s)"


def test_section_summaries():
    report = build_report(
        "O",
        None,
        [_rule(CheckStatus.FAIL), _rule(CheckStatus.WARNING, "x")],
        [_drift(CheckStatus.PASS)],
    )
    rules, drift = report.sections

    assert rules.summary == "Rules: 1 serious problem and 1 thing worth a look."
    assert drift.summary == "Nothing meaningful changed against the baseline."


def test_overview_facts_and_empty_columns():
    overview = dict(build_report("O", _profile(), None, None).overview)

    assert overview["Rows"] == "100"
    assert overview["Dates covered"] == "2024-01-01 to 2024-01-31"
    assert overview["Repeated key values"] == "2 (4 rows)"
    assert overview["Completely empty columns"] == "b"
