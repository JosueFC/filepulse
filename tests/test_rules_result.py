"""Unit tests for app.core.rules.result — the RuleResult data model.

These test the dataclass itself (construction, defaults, immutability),
independent of how the engine populates it — that populate-correctly
behavior is covered per rule type in tests/test_rules_engine.py.
"""

import pytest

from app.core.rules.result import RuleResult, RuleStatus
from app.core.rules.schema import RuleSeverity, RuleType


def test_ruleresult_requires_only_the_three_core_fields():
    """rule_id, status, and explanation are the only required fields —
    everything else has a sensible default, since not every rule type
    populates every optional field (e.g. offending_row_count is None for
    max_date_age)."""
    result = RuleResult(rule_id="r1", status=RuleStatus.PASS, explanation="all good")

    assert result.rule_id == "r1"
    assert result.status == RuleStatus.PASS
    assert result.explanation == "all good"
    assert result.offending_row_count is None
    assert result.observed_value is None
    assert result.expected_value is None
    assert result.rule_type is None
    assert result.column_name is None
    assert result.severity is None


def test_ruleresult_carries_the_full_formal_shape():
    result = RuleResult(
        rule_id="r2",
        status=RuleStatus.FAIL,
        explanation="Column 'price' has 2 row(s) with value(s) below the minimum (0).",
        offending_row_count=2,
        observed_value="-5.0",
        expected_value=">= 0",
        rule_type=RuleType.MIN_VALUE,
        column_name="price",
        severity=RuleSeverity.ERROR,
    )

    assert result.offending_row_count == 2
    assert result.observed_value == "-5.0"
    assert result.expected_value == ">= 0"
    assert result.rule_type == RuleType.MIN_VALUE
    assert result.column_name == "price"
    assert result.severity == RuleSeverity.ERROR


def test_ruleresult_is_frozen():
    result = RuleResult(rule_id="r3", status=RuleStatus.PASS, explanation="ok")
    with pytest.raises(AttributeError):
        result.status = RuleStatus.FAIL


def test_rulestatus_values():
    assert RuleStatus.PASS.value == "pass"
    assert RuleStatus.WARNING.value == "warning"
    assert RuleStatus.FAIL.value == "fail"
