"""Unit tests for app.core.ingestion — CSV upload and schema inference."""

import io

import pytest

from app.core.ingestion import IngestionError, load_csv, schema_to_dataframe

CLEAN_CSV = """name,age,height_m,is_active,signup_date
Alice,30,1.65,true,2024-01-15
Bob,25,1.80,false,2023-11-02
Carol,42,1.70,true,2022-06-30
"""

MIXED_TYPE_CSV = """id,value
1,100
2,abc
3,300
4,not_a_number
"""

UNPARSEABLE_DATE_CSV = """event,event_date
launch,2024-01-15
renewal,2024-02-30
cancel,not-a-date
"""


def test_clean_file_infers_correct_schema(tmp_path):
    """A well-formed file should parse fully and infer each column's type correctly."""
    path = tmp_path / "clean.csv"
    path.write_text(CLEAN_CSV, encoding="utf-8")

    df, schema = load_csv(path)

    assert list(df.columns) == ["name", "age", "height_m", "is_active", "signup_date"]
    assert len(df) == 3

    schema_map = {col.name: col.inferred_type for col in schema}
    assert schema_map == {
        "name": "string",
        "age": "integer",
        "height_m": "float",
        "is_active": "boolean",
        "signup_date": "date",
    }


def test_mixed_types_in_column_falls_back_to_string(tmp_path):
    """A column mixing numbers and free text should not crash — it should
    fall back to 'string' rather than raising, since real CSVs are messy."""
    path = tmp_path / "mixed.csv"
    path.write_text(MIXED_TYPE_CSV, encoding="utf-8")

    df, schema = load_csv(path)

    schema_map = {col.name: col.inferred_type for col in schema}
    assert schema_map["id"] == "integer"
    assert schema_map["value"] == "string"
    assert len(df) == 4


def test_empty_file_raises_clear_error(tmp_path):
    """An empty file must raise IngestionError with an actionable message."""
    path = tmp_path / "empty.csv"
    path.write_text("", encoding="utf-8")

    with pytest.raises(IngestionError, match="empty"):
        load_csv(path)


def test_unparseable_date_column_falls_back_to_string(tmp_path):
    """A date column with even one invalid entry should fall back to
    'string' rather than raising or silently dropping the bad row."""
    path = tmp_path / "bad_dates.csv"
    path.write_text(UNPARSEABLE_DATE_CSV, encoding="utf-8")

    df, schema = load_csv(path)

    schema_map = {col.name: col.inferred_type for col in schema}
    assert schema_map["event"] == "string"
    assert schema_map["event_date"] == "string"
    assert len(df) == 3  # no rows silently dropped


# --- Bonus coverage: buffers, delimiter validation, header-only files -----


def test_load_csv_accepts_a_file_like_buffer():
    """load_csv must work on an in-memory buffer, not just a path."""
    buffer = io.StringIO(CLEAN_CSV)

    df, schema = load_csv(buffer)

    assert len(df) == 3
    schema_map = {col.name: col.inferred_type for col in schema}
    assert schema_map["age"] == "integer"


def test_ragged_rows_raise_clear_parsing_error(tmp_path):
    """Rows with an inconsistent number of fields should raise a clear,
    actionable IngestionError rather than a raw pandas traceback. Depending
    on the ragged pattern, this surfaces as either a delimiter-detection
    failure or a field-count mismatch — both are acceptable, clear errors."""
    bad_csv = "a,b,c\n1,2,3\n4,5,6,7\n"
    path = tmp_path / "ragged.csv"
    path.write_text(bad_csv, encoding="utf-8")

    with pytest.raises(IngestionError, match="parse|delimiter"):
        load_csv(path)


def test_ragged_rows_raise_clear_parsing_error_with_explicit_delimiter(tmp_path):
    """When the delimiter is known/forced, ragged rows must surface pandas's
    field-count mismatch as a clear IngestionError, not a raw traceback."""
    bad_csv = "a,b,c\n1,2,3\n4,5,6,7\n"
    path = tmp_path / "ragged.csv"
    path.write_text(bad_csv, encoding="utf-8")

    with pytest.raises(IngestionError, match="parse"):
        load_csv(path, delimiter=",")


def test_header_only_file_raises_clear_error(tmp_path):
    """A file with only a header row and no data should raise, not return
    an empty-but-valid DataFrame silently."""
    path = tmp_path / "header_only.csv"
    path.write_text("a,b,c\n", encoding="utf-8")

    with pytest.raises(IngestionError, match="no data rows"):
        load_csv(path)


def test_missing_file_raises_clear_error(tmp_path):
    """A path that doesn't exist should raise IngestionError, not a raw OSError."""
    missing = tmp_path / "does_not_exist.csv"

    with pytest.raises(IngestionError, match="not found"):
        load_csv(missing)


def test_schema_to_dataframe_shape():
    """The schema helper should produce a two-column, one-row-per-column table."""
    _, schema = load_csv(io.StringIO(CLEAN_CSV))

    schema_df = schema_to_dataframe(schema)

    assert list(schema_df.columns) == ["column", "inferred_type"]
    assert len(schema_df) == 5
