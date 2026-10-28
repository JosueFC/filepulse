"""The shape of a rule: RuleDefinition and its supporting enums.

This module defines what a data quality rule *is* — its fields and the
constraints on those fields — as a pydantic model. It does not evaluate
rules against any dataset; that's deliberately a separate, later concern.
See docs/adr/0002-rule-schema-design.md for the full rationale.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.errors import FilePulseError

# Kept in sync with app.core.ingestion.SUPPORTED_TYPES — the type labels a
# column can be inferred as, and so the values an "expected_data_type" rule
# can meaningfully check for.
EXPECTED_DATA_TYPES = ("boolean", "integer", "float", "date", "string")


class RuleType(str, Enum):
    """The rule types planned for this milestone.

    See ADR-0002 for what each one means and its expected parameters.
    """

    UNIQUENESS = "uniqueness"
    NOT_NULL = "not_null"
    MIN_VALUE = "min_value"
    MAX_DATE_AGE = "max_date_age"
    NULL_RATE_THRESHOLD = "null_rate_threshold"
    COLUMN_PRESENCE = "column_presence"
    EXPECTED_DATA_TYPE = "expected_data_type"
    ROW_COUNT_RANGE = "row_count_range"


class RuleSeverity(str, Enum):
    """How seriously a rule violation should be treated once rules are
    evaluated. Not used for anything yet — recorded now so it's part of
    the rule's shape from the start.
    """

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


# Rule types that describe a property of the whole dataset rather than a
# single column. Every other rule type requires a column_name.
_DATASET_LEVEL_RULE_TYPES = frozenset({RuleType.ROW_COUNT_RANGE})


# --- Per-rule-type parameter validation -------------------------------
#
# Each rule type has a small, independent function that checks its
# `parameters` dict is shaped correctly. Dispatched from one model
# validator below via _PARAMETER_VALIDATORS, so adding a new rule type
# later means adding one function and one dict entry — not touching
# existing validation logic. This mirrors the same "small named function,
# dispatched by a registry" pattern used for SQL builders in profiler.py.


def _require_keys(parameters: dict[str, Any], keys: tuple[str, ...]) -> None:
    missing = [k for k in keys if k not in parameters]
    if missing:
        raise ValueError(f"missing required parameter(s): {', '.join(missing)}")


def _require_number(parameters: dict[str, Any], key: str, *, positive: bool = False) -> None:
    value = parameters[key]
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ValueError(f"parameter {key!r} must be numeric, got {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"parameter {key!r} must be a finite number, got {value!r}")
    if positive and value <= 0:
        raise ValueError(f"parameter {key!r} must be positive, got {value!r}")


def _no_parameters_expected(parameters: dict[str, Any]) -> None:
    if parameters:
        raise ValueError(f"does not accept parameters, got: {sorted(parameters)}")


def _validate_min_value_parameters(parameters: dict[str, Any]) -> None:
    _require_keys(parameters, ("min_value",))
    _require_number(parameters, "min_value")


def _validate_max_date_age_parameters(parameters: dict[str, Any]) -> None:
    _require_keys(parameters, ("max_age_days",))
    _require_number(parameters, "max_age_days", positive=True)


def _validate_null_rate_threshold_parameters(parameters: dict[str, Any]) -> None:
    _require_keys(parameters, ("max_null_rate",))
    _require_number(parameters, "max_null_rate")
    value = parameters["max_null_rate"]
    if not 0 <= value <= 1:
        raise ValueError(f"parameter 'max_null_rate' must be between 0 and 1, got {value!r}")


def _validate_expected_data_type_parameters(parameters: dict[str, Any]) -> None:
    _require_keys(parameters, ("expected_type",))
    value = parameters["expected_type"]
    if value not in EXPECTED_DATA_TYPES:
        raise ValueError(
            f"parameter 'expected_type' must be one of {EXPECTED_DATA_TYPES}, got {value!r}"
        )


def _validate_row_count_range_parameters(parameters: dict[str, Any]) -> None:
    min_rows = parameters.get("min_rows")
    max_rows = parameters.get("max_rows")
    if min_rows is None and max_rows is None:
        raise ValueError("requires at least one of 'min_rows' or 'max_rows'")
    for key, value in (("min_rows", min_rows), ("max_rows", max_rows)):
        if value is not None and (not isinstance(value, int | float) or isinstance(value, bool)):
            raise ValueError(f"parameter {key!r} must be numeric, got {value!r}")
    if min_rows is not None and max_rows is not None and min_rows > max_rows:
        raise ValueError(
            f"parameter 'min_rows' ({min_rows}) must not exceed 'max_rows' ({max_rows})"
        )


_PARAMETER_VALIDATORS: dict[RuleType, Callable[[dict[str, Any]], None]] = {
    RuleType.UNIQUENESS: _no_parameters_expected,
    RuleType.NOT_NULL: _no_parameters_expected,
    RuleType.MIN_VALUE: _validate_min_value_parameters,
    RuleType.MAX_DATE_AGE: _validate_max_date_age_parameters,
    RuleType.NULL_RATE_THRESHOLD: _validate_null_rate_threshold_parameters,
    RuleType.COLUMN_PRESENCE: _no_parameters_expected,
    RuleType.EXPECTED_DATA_TYPE: _validate_expected_data_type_parameters,
    RuleType.ROW_COUNT_RANGE: _validate_row_count_range_parameters,
}


class RuleDefinition(BaseModel):
    """A single data quality rule, as data.

    This describes *what* to check, not *how* — there is no evaluation
    logic here. A RuleDefinition is meant to be stored (as a JSON row, in
    a future database table, etc.) and later handed to a separate
    evaluator that knows how to turn each rule_type into an actual check
    against a DataFrame or DuckDB query.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    rule_id: str = Field(min_length=1, description="A unique identifier for this rule.")
    column_name: str | None = Field(
        default=None,
        description=(
            "The column this rule applies to. Required for all rule types "
            "except dataset-level ones (currently just row_count_range)."
        ),
    )
    rule_type: RuleType
    parameters: dict[str, Any] = Field(
        default_factory=dict,
        description="Rule-type-specific parameters, e.g. {'min_value': 0}.",
    )
    severity: RuleSeverity = RuleSeverity.ERROR

    @field_validator("rule_id")
    @classmethod
    def _rule_id_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("rule_id must not be blank")
        return value

    @field_validator("column_name")
    @classmethod
    def _column_name_not_blank_if_given(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("column_name must not be blank if provided")
        return value

    @model_validator(mode="after")
    def _check_column_name_matches_rule_type(self) -> RuleDefinition:
        is_dataset_level = self.rule_type in _DATASET_LEVEL_RULE_TYPES
        if is_dataset_level and self.column_name is not None:
            raise ValueError(
                f"rule_type {self.rule_type.value!r} is dataset-level and must not "
                "specify a column_name"
            )
        if not is_dataset_level and self.column_name is None:
            raise ValueError(f"rule_type {self.rule_type.value!r} requires a column_name")
        return self

    @model_validator(mode="after")
    def _check_parameters_shape(self) -> RuleDefinition:
        validate = _PARAMETER_VALIDATORS[self.rule_type]
        try:
            validate(self.parameters)
        except ValueError as exc:
            raise ValueError(f"rule_type {self.rule_type.value!r}: {exc}") from exc
        return self


class RuleConfigError(FilePulseError):
    """Raised when a rule *configuration* (a JSON array of rules) can't even
    be parsed — malformed JSON, or a top-level value that isn't a list.

    A problem with one individual rule's shape (a missing parameter, an
    unknown rule_type, ...) raises pydantic's ValidationError directly
    instead, the same way constructing a single bad RuleDefinition already
    does — this mirrors the "deliberate inconsistency" ADR-0002 already
    documents: pydantic is the native validation error type for rule
    *shape*, or RuleConfigError only for problems below that level.
    """


def _reject_json_constant(name: str) -> float:
    """json.loads accepts NaN / Infinity / -Infinity by default; a rule
    threshold of NaN breaks the SQL and one of Infinity can never fail."""
    raise RuleConfigError(f"Rule configuration JSON must not contain {name}.")


def rules_to_json(rules: Sequence[RuleDefinition], *, indent: int | None = 2) -> str:
    """Serialize a list of rules to JSON.

    This is the "active rule configuration" persistence mechanism: the
    same JSON-export/import stand-in for real persistence that
    app.core.config uses for DatasetProject (see its module docstring and
    README's "Known Limitations") — there is still no database or
    file-based rule store, just a downloadable/re-uploadable JSON blob.
    """
    return json.dumps([rule.model_dump(mode="json") for rule in rules], indent=indent)


def rules_from_json(text: str) -> list[RuleDefinition]:
    """Parse a list of rules from JSON produced by `rules_to_json()`."""
    try:
        data = json.loads(text, parse_constant=_reject_json_constant)
    except json.JSONDecodeError as exc:
        raise RuleConfigError(f"Could not parse rule configuration JSON: {exc}") from exc

    if not isinstance(data, list):
        raise RuleConfigError("Rule configuration JSON must be an array of rule objects.")

    return [RuleDefinition.model_validate(item) for item in data]
