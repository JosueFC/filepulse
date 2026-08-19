"""Unit tests for app.core.drift.schema_drift.

Uses small, hand-built ProfileReport/ColumnProfile fixtures rather than
running the real profiler — this module only cares about comparing two
already-computed reports, so there's no need to involve DuckDB or a
DataFrame at all.
"""

from app.core.drift.schema_drift import TypeChange, detect_schema_drift
from app.core.profiler import ColumnProfile, ProfileReport


def make_column(name: str, *, inferred_type: str = "string", null_rate: float = 0.0):
    return ColumnProfile(
        name=name,
        null_count=0,
        null_rate=null_rate,
        distinct_count=1,
        inferred_type=inferred_type,
    )


def make_report(columns: list[ColumnProfile]) -> ProfileReport:
    return ProfileReport(
        row_count=100,
        column_count=len(columns),
        columns=tuple(columns),
        metric_summaries=(),
        primary_key_duplicate_group_count=0,
        primary_key_duplicate_row_count=0,
        date_min=None,
        date_max=None,
        date_unparseable_count=0,
        sql_statements={},
    )


def test_no_drift_when_columns_and_types_are_identical():
    baseline = make_report(
        [make_column("id", inferred_type="integer"), make_column("region", inferred_type="string")]
    )
    current = make_report(
        [make_column("id", inferred_type="integer"), make_column("region", inferred_type="string")]
    )

    result = detect_schema_drift(baseline, current)

    assert result.added_columns == ()
    assert result.removed_columns == ()
    assert result.type_changes == ()
    assert result.has_drift is False


def test_added_column_is_detected():
    baseline = make_report([make_column("id", inferred_type="integer")])
    current = make_report(
        [
            make_column("id", inferred_type="integer"),
            make_column("new_field", inferred_type="string"),
        ]
    )

    result = detect_schema_drift(baseline, current)

    assert result.added_columns == ("new_field",)
    assert result.removed_columns == ()
    assert result.type_changes == ()
    assert result.has_drift is True


def test_removed_column_is_detected():
    baseline = make_report(
        [
            make_column("id", inferred_type="integer"),
            make_column("legacy_field", inferred_type="string"),
        ]
    )
    current = make_report([make_column("id", inferred_type="integer")])

    result = detect_schema_drift(baseline, current)

    assert result.added_columns == ()
    assert result.removed_columns == ("legacy_field",)
    assert result.has_drift is True


def test_type_change_is_detected():
    baseline = make_report([make_column("amount", inferred_type="integer")])
    current = make_report([make_column("amount", inferred_type="float")])

    result = detect_schema_drift(baseline, current)

    assert result.added_columns == ()
    assert result.removed_columns == ()
    assert result.type_changes == (
        TypeChange(column_name="amount", baseline_type="integer", current_type="float"),
    )
    assert result.has_drift is True


def test_multiple_added_and_removed_columns_are_sorted():
    """Results are sorted by name, not insertion order — deterministic
    output regardless of how the columns happened to be ordered."""
    baseline = make_report([make_column("z_old"), make_column("a_old")])
    current = make_report([make_column("m_new"), make_column("b_new")])

    result = detect_schema_drift(baseline, current)

    assert result.added_columns == ("b_new", "m_new")
    assert result.removed_columns == ("a_old", "z_old")


def test_added_and_removed_columns_are_not_also_reported_as_type_changes():
    """A column only present on one side has nothing to compare its type
    against — it must show up as added/removed only, never in
    type_changes."""
    baseline = make_report([make_column("only_in_baseline", inferred_type="integer")])
    current = make_report([make_column("only_in_current", inferred_type="string")])

    result = detect_schema_drift(baseline, current)

    assert result.added_columns == ("only_in_current",)
    assert result.removed_columns == ("only_in_baseline",)
    assert result.type_changes == ()


def test_combined_drift_all_three_kinds_at_once():
    baseline = make_report(
        [
            make_column("id", inferred_type="integer"),
            make_column("amount", inferred_type="integer"),
            make_column("legacy_field", inferred_type="string"),
        ]
    )
    current = make_report(
        [
            make_column("id", inferred_type="integer"),  # unchanged
            make_column("amount", inferred_type="float"),  # type changed
            make_column("new_field", inferred_type="boolean"),  # added
        ]
    )

    result = detect_schema_drift(baseline, current)

    assert result.added_columns == ("new_field",)
    assert result.removed_columns == ("legacy_field",)
    assert result.type_changes == (
        TypeChange(column_name="amount", baseline_type="integer", current_type="float"),
    )
    assert result.has_drift is True


def test_empty_reports_have_no_drift():
    baseline = make_report([])
    current = make_report([])

    result = detect_schema_drift(baseline, current)

    assert result.has_drift is False
