"""The exported HTML report: generated from fixture data through the real
rules engine and drift pipeline, then checked for the content a reader relies
on. If a later change silently drops or garbles part of the report, these fail.
"""

from html.parser import HTMLParser

import duckdb
import pandas as pd

from app.core.config import DatasetProject
from app.core.drift.pipeline import run_drift_checks
from app.core.profiler import profile_dataset
from app.core.report import build_report
from app.core.report_export import render_html
from app.core.rules.engine import evaluate_rules
from app.core.rules.schema import RuleDefinition, RuleSeverity, RuleType

PROJECT = DatasetProject(
    name="Orders Q1",
    primary_key="order_id",
    date_column="order_date",
    dimension_columns=("region",),
    metric_columns=("revenue",),
)

BASELINE = pd.DataFrame(
    {
        "order_id": [1, 2, 3, 4, 5, 6, 7, 8],
        "order_date": ["2024-01-15"] * 8,
        "region": ["West", "East", "West", "East", "North", "North", "East", "West"],
        "revenue": [100.0, 200.0, 150.0, 90.0, 50.0, 60.0, 70.0, 80.0],
    }
)
CURRENT = pd.DataFrame(
    {
        "order_id": [1, 2, 3, 3],  # 3 is duplicated -> uniqueness FAIL
        "order_date": ["2024-01-15"] * 4,
        "region": ["West", "East", "West", "West"],
        "revenue": [100.0, 200.0, 150.0, 999.0],
    }
)


def _report():
    rules = [
        RuleDefinition(
            rule_id="uniqueness__order_id",
            column_name="order_id",
            rule_type=RuleType.UNIQUENESS,
            parameters={},
            severity=RuleSeverity.ERROR,
        ),
        RuleDefinition(
            rule_id="not_null__region",
            column_name="region",
            rule_type=RuleType.NOT_NULL,
            parameters={},
            severity=RuleSeverity.ERROR,
        ),
    ]
    con = duckdb.connect()
    try:
        results = evaluate_rules(CURRENT, con, rules)
    finally:
        con.close()
    drift = run_drift_checks(BASELINE, CURRENT, PROJECT)
    return build_report(PROJECT.name, profile_dataset(CURRENT, PROJECT), results, drift)


class _Collector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str | None]] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        self.attrs.extend(attrs)


def test_export_contains_the_key_content():
    report = _report()
    html = render_html(report, generated_on="2026-10-28")

    assert html.startswith("<!DOCTYPE html>")
    assert "<title>FilePulse report - Orders Q1</title>" in html
    assert "Generated 2026-10-28" in html
    # The verdict, counts and both sections.
    assert report.headline in html
    assert "Data quality checks" in html
    assert "Changes since the baseline" in html
    # The actual findings: duplicate key, and the row-count drop 8 -> 4.
    assert "PROBLEM" in html
    assert "Uniqueness: order_id" in html
    assert "Row count went from 8 to 4" in html
    # Technical numbers and the file overview are there too.
    assert "Technical detail:" in html
    assert "About this file" in html
    assert "Repeated key values" in html


def test_every_finding_in_the_report_appears_in_the_export():
    report = _report()
    html = render_html(report)

    from html import escape

    for section in report.sections:
        for item in section.items:
            assert escape(item.explanation) in html


def test_export_is_self_contained_and_script_free():
    parser = _Collector()
    parser.feed(render_html(_report()))

    assert "script" not in parser.tags
    assert "link" not in parser.tags and "img" not in parser.tags
    assert not [v for k, v in parser.attrs if k in {"src", "href"}]
    assert {"html", "head", "body", "style", "title"} <= set(parser.tags)


def test_text_from_the_data_is_escaped():
    hostile = "<script>alert(1)</script><img src=http://evil/x.png>"
    current = CURRENT.assign(region=["West", "East", "West", hostile])
    drift = run_drift_checks(BASELINE, current, PROJECT)
    report = build_report(hostile, None, None, drift)

    html = render_html(report)
    parser = _Collector()
    parser.feed(html)

    assert "<script>" not in html
    assert "script" not in parser.tags and "img" not in parser.tags
    assert "&lt;script&gt;" in html  # shown as text, not executed


def test_export_is_reproducible():
    report = _report()

    assert render_html(report, generated_on="2026-10-28") == render_html(
        report, generated_on="2026-10-28"
    )


def test_export_when_nothing_was_run_says_so():
    html = render_html(build_report("Orders", None, None, None))

    assert "No checks have been run yet." in html
    assert "have not been run on this file yet" in html
    assert 'class="counts"' not in html
