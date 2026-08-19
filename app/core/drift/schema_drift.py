"""Schema drift: added, removed, and type-changed columns between two
profiling runs.

Compares two `ProfileReport`s (see app.core.profiler) by column name and
`ColumnProfile.inferred_type` — no threshold involved here. A column is
either present in both, added, removed, or has a different inferred type;
there's no partial-credit "changed enough" question the way there is for
null-rate drift (see null_drift.py). Pure comparison logic — no DuckDB, no
DataFrame access, no Streamlit imports. See docs/adr/0001.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.profiler import ProfileReport


@dataclass(frozen=True)
class TypeChange:
    """A single column whose inferred type differs between the two runs."""

    column_name: str
    baseline_type: str
    current_type: str


@dataclass(frozen=True)
class SchemaDriftResult:
    """What changed about the set of columns and their types.

    `added_columns` and `removed_columns` are sorted tuples of column
    names; `type_changes` is sorted by column name. Sorted rather than
    insertion-ordered so results are deterministic and diffable run to
    run, independent of dict/set iteration order.
    """

    added_columns: tuple[str, ...]
    removed_columns: tuple[str, ...]
    type_changes: tuple[TypeChange, ...]

    @property
    def has_drift(self) -> bool:
        return bool(self.added_columns or self.removed_columns or self.type_changes)


def detect_schema_drift(baseline: ProfileReport, current: ProfileReport) -> SchemaDriftResult:
    """Compare `baseline` against `current` and report schema-level drift.

    A column present in both reports but with a different
    `inferred_type` is reported as a type change. Columns present in only
    one report are reported as added or removed — they are never also
    reported as a type change, since there's nothing on the other side to
    compare against.
    """
    baseline_by_name = {c.name: c for c in baseline.columns}
    current_by_name = {c.name: c for c in current.columns}

    added = tuple(sorted(set(current_by_name) - set(baseline_by_name)))
    removed = tuple(sorted(set(baseline_by_name) - set(current_by_name)))

    common_columns = sorted(set(baseline_by_name) & set(current_by_name))
    type_changes = tuple(
        TypeChange(
            column_name=name,
            baseline_type=baseline_by_name[name].inferred_type,
            current_type=current_by_name[name].inferred_type,
        )
        for name in common_columns
        if baseline_by_name[name].inferred_type != current_by_name[name].inferred_type
    )

    return SchemaDriftResult(
        added_columns=added, removed_columns=removed, type_changes=type_changes
    )
