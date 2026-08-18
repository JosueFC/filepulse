"""Unit tests for app.core.rules.schema — the shape of a rule.

No evaluation logic is tested here (there isn't any yet) — only that
RuleDefinition accepts well-formed rules and rejects malformed ones with a
clear error, for each of the eight rule types planned in ADR-0002.
"""

import pytest
from pydantic import ValidationError

from app.core.rules.schema import (
    RuleConfigError,
    RuleDefinition,
    RuleSeverity,
    RuleType,
    rules_from_json,
    rules_to_json,
)

# --- Column-scoped rule types: valid cases -------------------------------


def test_uniqueness_rule_is_valid():
    rule = RuleDefinition(rule_id="r1", column_name="order_id", rule_type=RuleType.UNIQUENESS)
    assert rule.rule_type == RuleType.UNIQUENESS
    assert rule.parameters == {}
    assert rule.severity == RuleSeverity.ERROR  # default


def test_not_null_rule_is_valid():
    rule = RuleDefinition(rule_id="r2", column_name="email", rule_type=RuleType.NOT_NULL)
    assert rule.column_name == "email"


def test_min_value_rule_is_valid():
    rule = RuleDefinition(
        rule_id="r3",
        column_name="price",
        rule_type=RuleType.MIN_VALUE,
        parameters={"min_value": 0},
    )
    assert rule.parameters["min_value"] == 0


def test_max_date_age_rule_is_valid():
    rule = RuleDefinition(
        rule_id="r4",
        column_name="order_date",
        rule_type=RuleType.MAX_DATE_AGE,
        parameters={"max_age_days": 30},
    )
    assert rule.parameters["max_age_days"] == 30


def test_null_rate_threshold_rule_is_valid():
    rule = RuleDefinition(
        rule_id="r5",
        column_name="region",
        rule_type=RuleType.NULL_RATE_THRESHOLD,
        parameters={"max_null_rate": 0.05},
        severity=RuleSeverity.WARNING,
    )
    assert rule.parameters["max_null_rate"] == 0.05
    assert rule.severity == RuleSeverity.WARNING


def test_column_presence_rule_is_valid():
    rule = RuleDefinition(
        rule_id="r6", column_name="customer_id", rule_type=RuleType.COLUMN_PRESENCE
    )
    assert rule.rule_type == RuleType.COLUMN_PRESENCE


def test_expected_data_type_rule_is_valid():
    rule = RuleDefinition(
        rule_id="r7",
        column_name="revenue",
        rule_type=RuleType.EXPECTED_DATA_TYPE,
        parameters={"expected_type": "float"},
    )
    assert rule.parameters["expected_type"] == "float"


# --- Dataset-level rule type: valid cases --------------------------------


def test_row_count_range_rule_with_both_bounds_is_valid():
    rule = RuleDefinition(
        rule_id="r8",
        rule_type=RuleType.ROW_COUNT_RANGE,
        parameters={"min_rows": 1, "max_rows": 1_000_000},
    )
    assert rule.column_name is None


def test_row_count_range_rule_with_only_min_is_valid():
    rule = RuleDefinition(
        rule_id="r9", rule_type=RuleType.ROW_COUNT_RANGE, parameters={"min_rows": 1}
    )
    assert rule.parameters == {"min_rows": 1}


def test_row_count_range_rule_with_only_max_is_valid():
    rule = RuleDefinition(
        rule_id="r10", rule_type=RuleType.ROW_COUNT_RANGE, parameters={"max_rows": 500}
    )
    assert rule.parameters == {"max_rows": 500}


# --- Invalid: column_name requirement mismatched with rule_type ----------


def test_column_scoped_rule_without_column_name_is_rejected():
    with pytest.raises(ValidationError, match="requires a column_name"):
        RuleDefinition(rule_id="bad1", rule_type=RuleType.NOT_NULL)


def test_row_count_range_with_column_name_is_rejected():
    """row_count_range is dataset-level; giving it a column_name is invalid,
    not just ignored, so a mistaken rule definition fails loudly."""
    with pytest.raises(ValidationError, match="dataset-level"):
        RuleDefinition(
            rule_id="bad2",
            column_name="order_id",
            rule_type=RuleType.ROW_COUNT_RANGE,
            parameters={"min_rows": 1},
        )


def test_blank_column_name_is_rejected():
    with pytest.raises(ValidationError, match="column_name must not be blank"):
        RuleDefinition(rule_id="bad3", column_name="   ", rule_type=RuleType.NOT_NULL)


# --- Invalid: rule_id -----------------------------------------------------


def test_blank_rule_id_is_rejected():
    with pytest.raises(ValidationError, match="rule_id must not be blank"):
        RuleDefinition(rule_id="   ", column_name="x", rule_type=RuleType.NOT_NULL)


def test_empty_rule_id_is_rejected():
    with pytest.raises(ValidationError):
        RuleDefinition(rule_id="", column_name="x", rule_type=RuleType.NOT_NULL)


# --- Invalid: unknown rule_type / extra fields ----------------------------


def test_unknown_rule_type_is_rejected():
    with pytest.raises(ValidationError):
        RuleDefinition(rule_id="bad4", column_name="x", rule_type="not_a_real_rule_type")


def test_unexpected_extra_field_is_rejected():
    """The model forbids extra fields — a typo'd field name should fail
    loudly rather than being silently ignored."""
    with pytest.raises(ValidationError):
        RuleDefinition(
            rule_id="bad5",
            column_name="x",
            rule_type=RuleType.NOT_NULL,
            unexpected_field="oops",
        )


# --- Invalid: per-rule-type parameter shape -------------------------------


def test_min_value_missing_parameter_is_rejected():
    with pytest.raises(ValidationError, match="missing required parameter"):
        RuleDefinition(rule_id="bad6", column_name="price", rule_type=RuleType.MIN_VALUE)


def test_min_value_non_numeric_parameter_is_rejected():
    with pytest.raises(ValidationError, match="must be numeric"):
        RuleDefinition(
            rule_id="bad7",
            column_name="price",
            rule_type=RuleType.MIN_VALUE,
            parameters={"min_value": "not a number"},
        )


def test_max_date_age_non_positive_parameter_is_rejected():
    with pytest.raises(ValidationError, match="must be positive"):
        RuleDefinition(
            rule_id="bad8",
            column_name="order_date",
            rule_type=RuleType.MAX_DATE_AGE,
            parameters={"max_age_days": 0},
        )


def test_null_rate_threshold_out_of_range_is_rejected():
    with pytest.raises(ValidationError, match="between 0 and 1"):
        RuleDefinition(
            rule_id="bad9",
            column_name="region",
            rule_type=RuleType.NULL_RATE_THRESHOLD,
            parameters={"max_null_rate": 1.5},
        )


def test_expected_data_type_invalid_value_is_rejected():
    with pytest.raises(ValidationError, match="must be one of"):
        RuleDefinition(
            rule_id="bad10",
            column_name="revenue",
            rule_type=RuleType.EXPECTED_DATA_TYPE,
            parameters={"expected_type": "banana"},
        )


def test_row_count_range_with_no_bounds_is_rejected():
    with pytest.raises(ValidationError, match="min_rows.*max_rows"):
        RuleDefinition(rule_id="bad11", rule_type=RuleType.ROW_COUNT_RANGE, parameters={})


def test_row_count_range_min_greater_than_max_is_rejected():
    with pytest.raises(ValidationError, match="must not exceed"):
        RuleDefinition(
            rule_id="bad12",
            rule_type=RuleType.ROW_COUNT_RANGE,
            parameters={"min_rows": 100, "max_rows": 10},
        )


def test_uniqueness_rejects_unexpected_parameters():
    """uniqueness/not_null/column_presence take no parameters — passing
    any should fail rather than being silently ignored."""
    with pytest.raises(ValidationError, match="does not accept parameters"):
        RuleDefinition(
            rule_id="bad13",
            column_name="order_id",
            rule_type=RuleType.UNIQUENESS,
            parameters={"unexpected": True},
        )


# --- Serialization (comes for free from pydantic, but worth confirming) --


def test_rule_round_trips_through_model_dump_json():
    original = RuleDefinition(
        rule_id="r11",
        column_name="revenue",
        rule_type=RuleType.MIN_VALUE,
        parameters={"min_value": 0},
        severity=RuleSeverity.WARNING,
    )

    restored = RuleDefinition.model_validate_json(original.model_dump_json())

    assert restored == original


def test_rule_definition_is_frozen():
    """Rules are immutable once constructed — attempting to mutate a field
    after creation should fail."""
    rule = RuleDefinition(rule_id="r12", column_name="x", rule_type=RuleType.NOT_NULL)
    with pytest.raises(ValidationError):
        rule.rule_id = "changed"


# --- Rule configuration (list-level) JSON round-trip -----------------------


def test_rules_to_json_and_back_preserves_all_rules():
    rules = [
        RuleDefinition(rule_id="r1", column_name="order_id", rule_type=RuleType.UNIQUENESS),
        RuleDefinition(
            rule_id="r2",
            rule_type=RuleType.ROW_COUNT_RANGE,
            parameters={"min_rows": 1},
            severity=RuleSeverity.WARNING,
        ),
        RuleDefinition(
            rule_id="r3",
            column_name="revenue",
            rule_type=RuleType.MIN_VALUE,
            parameters={"min_value": 0},
        ),
    ]

    restored = rules_from_json(rules_to_json(rules))

    assert restored == rules


def test_rules_to_json_empty_list_round_trips():
    restored = rules_from_json(rules_to_json([]))
    assert restored == []


def test_rules_from_json_malformed_json_raises_rule_config_error():
    with pytest.raises(RuleConfigError, match="parse"):
        rules_from_json("{not valid json")


def test_rules_from_json_non_list_top_level_raises_rule_config_error():
    with pytest.raises(RuleConfigError, match="array"):
        rules_from_json('{"rule_id": "r1"}')


def test_rules_from_json_invalid_rule_shape_raises_validation_error_not_wrapped():
    """A malformed individual rule inside an otherwise-valid JSON array
    should surface pydantic's ValidationError directly, not a
    RuleConfigError — matching how a single bad RuleDefinition already
    reports errors (see ADR-0002 on this being deliberate, not an
    inconsistency introduced by accident)."""
    bad_json = '[{"rule_id": "r1", "column_name": "price", "rule_type": "min_value"}]'

    with pytest.raises(ValidationError, match="missing required parameter"):
        rules_from_json(bad_json)
