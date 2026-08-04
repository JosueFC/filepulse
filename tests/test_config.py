"""Unit tests for app.core.config — dataset project configuration."""

import pytest

from app.core.config import (
    ConfigError,
    DatasetProject,
    create_dataset_project,
    load_config,
    save_config,
    validate_against_schema,
)

AVAILABLE_COLUMNS = ["order_id", "order_date", "region", "product", "revenue", "units"]


def test_valid_config_builds_successfully():
    """A config whose selections all exist in the schema should build cleanly."""
    project = create_dataset_project(
        name="Sales Overview",
        primary_key="order_id",
        date_column="order_date",
        dimension_columns=["region", "product"],
        metric_columns=["revenue", "units"],
        available_columns=AVAILABLE_COLUMNS,
    )

    assert project.name == "Sales Overview"
    assert project.primary_key == "order_id"
    assert project.date_column == "order_date"
    assert project.dimension_columns == ("region", "product")
    assert project.metric_columns == ("revenue", "units")


def test_valid_config_with_no_dimensions_or_metrics():
    """Dimension/metric columns are optional — a minimal config should still build."""
    project = create_dataset_project(
        name="Minimal",
        primary_key="order_id",
        date_column="order_date",
        available_columns=AVAILABLE_COLUMNS,
    )

    assert project.dimension_columns == ()
    assert project.metric_columns == ()


def test_invalid_primary_key_reference_raises():
    """Selecting a primary key column that doesn't exist in the schema must raise."""
    with pytest.raises(ConfigError, match="primary_key"):
        create_dataset_project(
            name="Bad Config",
            primary_key="does_not_exist",
            date_column="order_date",
            available_columns=AVAILABLE_COLUMNS,
        )


def test_invalid_dimension_column_reference_raises():
    """Selecting a dimension column that doesn't exist in the schema must raise,
    and the error should name the offending column."""
    with pytest.raises(ConfigError, match="ghost_column"):
        create_dataset_project(
            name="Bad Config",
            primary_key="order_id",
            date_column="order_date",
            dimension_columns=["region", "ghost_column"],
            available_columns=AVAILABLE_COLUMNS,
        )


def test_multiple_invalid_columns_all_reported():
    """When several selected columns are invalid, the error should mention all
    of the affected fields, not just the first one found."""
    with pytest.raises(ConfigError) as exc_info:
        create_dataset_project(
            name="Bad Config",
            primary_key="fake_key",
            date_column="fake_date",
            available_columns=AVAILABLE_COLUMNS,
        )
    message = str(exc_info.value)
    assert "primary_key" in message
    assert "date_column" in message


def test_empty_name_raises():
    with pytest.raises(ConfigError, match="name"):
        DatasetProject(name="", primary_key="order_id", date_column="order_date")


def test_empty_primary_key_raises():
    with pytest.raises(ConfigError, match="primary key"):
        DatasetProject(name="My Project", primary_key="", date_column="order_date")


def test_empty_date_column_raises():
    with pytest.raises(ConfigError, match="date column"):
        DatasetProject(name="My Project", primary_key="order_id", date_column="")


# --- JSON round-trip -------------------------------------------------------


def test_json_round_trip_preserves_all_fields():
    """to_json() followed by from_json() must reproduce an identical config."""
    original = create_dataset_project(
        name="Sales Overview",
        primary_key="order_id",
        date_column="order_date",
        dimension_columns=["region", "product"],
        metric_columns=["revenue", "units"],
        available_columns=AVAILABLE_COLUMNS,
    )

    json_text = original.to_json()
    restored = DatasetProject.from_json(json_text)

    assert restored == original


def test_json_round_trip_with_empty_dimensions_and_metrics():
    original = create_dataset_project(
        name="Minimal",
        primary_key="order_id",
        date_column="order_date",
        available_columns=AVAILABLE_COLUMNS,
    )

    restored = DatasetProject.from_json(original.to_json())

    assert restored == original
    assert restored.dimension_columns == ()
    assert restored.metric_columns == ()


def test_from_json_invalid_json_raises_clear_error():
    with pytest.raises(ConfigError, match="parse"):
        DatasetProject.from_json("{not valid json")


def test_from_json_missing_required_field_raises_clear_error():
    with pytest.raises(ConfigError, match="primary_key"):
        DatasetProject.from_json('{"name": "X", "date_column": "order_date"}')


def test_from_dict_rejects_non_dict_input():
    with pytest.raises(ConfigError, match="JSON object"):
        DatasetProject.from_dict(["not", "a", "dict"])


# --- File-based save/load ---------------------------------------------------


def test_save_and_load_config_round_trip(tmp_path):
    project = create_dataset_project(
        name="Sales Overview",
        primary_key="order_id",
        date_column="order_date",
        dimension_columns=["region"],
        metric_columns=["revenue"],
        available_columns=AVAILABLE_COLUMNS,
    )
    path = tmp_path / "config.json"

    save_config(project, path)
    loaded = load_config(path)

    assert loaded == project


def test_load_config_missing_file_raises_clear_error(tmp_path):
    missing_path = tmp_path / "does_not_exist.json"

    with pytest.raises(ConfigError, match="not found"):
        load_config(missing_path)


# --- Re-validating a loaded config against a (possibly new) schema --------


def test_validate_against_schema_passes_when_columns_still_present():
    project = create_dataset_project(
        name="Sales Overview",
        primary_key="order_id",
        date_column="order_date",
        dimension_columns=["region"],
        available_columns=AVAILABLE_COLUMNS,
    )

    # Should not raise.
    validate_against_schema(project, AVAILABLE_COLUMNS)


def test_validate_against_schema_raises_when_a_new_file_lacks_a_column():
    """Simulates importing a saved config, then applying it to a newly
    uploaded file whose schema no longer has one of the referenced columns."""
    project = create_dataset_project(
        name="Sales Overview",
        primary_key="order_id",
        date_column="order_date",
        dimension_columns=["region"],
        available_columns=AVAILABLE_COLUMNS,
    )

    new_file_columns = ["order_id", "order_date", "product", "revenue"]  # no "region"

    with pytest.raises(ConfigError, match="region"):
        validate_against_schema(project, new_file_columns)
