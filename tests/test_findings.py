"""The shared Finding shape: rules and drift report through one base class."""

from app.core.drift.pipeline import DriftFinding, DriftType
from app.core.findings import CheckStatus, Finding, format_detail
from app.core.rules.result import RuleResult, RuleStatus


def test_rule_result_and_drift_finding_share_the_finding_base():
    rule = RuleResult(rule_id="r1", status=CheckStatus.PASS, explanation="ok")
    drift = DriftFinding(
        finding_id="schema:ok",
        drift_type=DriftType.SCHEMA,
        status=CheckStatus.PASS,
        explanation="ok",
    )

    assert isinstance(rule, Finding)
    assert isinstance(drift, Finding)


def test_rule_status_is_the_shared_check_status():
    assert RuleStatus is CheckStatus


def test_format_detail_needs_both_values():
    both = Finding(status=CheckStatus.FAIL, explanation="x", observed_value="1", expected_value="2")
    only_one = Finding(status=CheckStatus.FAIL, explanation="x", observed_value="1")

    assert format_detail(both) == "observed: 1, expected: 2"
    assert format_detail(only_one) == ""
