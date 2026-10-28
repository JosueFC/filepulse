"""Dataset project configuration.

A "dataset project" records how a user wants FilePulse to interpret an
uploaded file: which column is the primary key, which is the date column,
and which columns are dimensions vs. metrics. Pure Python — no Streamlit
imports. See docs/adr/0001.

NOTE ON PERSISTENCE: JSON export/import (`to_json`/`from_json`,
`save_config`/`load_config`) is a stand-in for real configuration
persistence. There is no database or storage backend yet — a config only
survives across sessions if the user manually downloads and re-uploads the
JSON file. See the "Known Limitations" section in README.md.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from app.core.errors import FilePulseError


class ConfigError(FilePulseError):
    """Raised when a dataset project configuration is invalid."""


@dataclass(frozen=True)
class DatasetProject:
    """A validated dataset project: which columns play which role.

    Construct via `create_dataset_project()` rather than calling this
    directly when you need schema validation (checking that the selected
    columns actually exist in an uploaded file) — the dataclass itself only
    enforces that required fields are non-empty.
    """

    name: str
    primary_key: str
    date_column: str
    dimension_columns: tuple[str, ...] = field(default_factory=tuple)
    metric_columns: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ConfigError("Project name must not be empty.")
        if not self.primary_key or not self.primary_key.strip():
            raise ConfigError("A primary key column must be selected.")
        if not self.date_column or not self.date_column.strip():
            raise ConfigError("A date column must be selected.")
        # Normalize list/other sequence inputs to tuples (dataclass is frozen).
        object.__setattr__(self, "dimension_columns", tuple(self.dimension_columns))
        object.__setattr__(self, "metric_columns", tuple(self.metric_columns))
        _validate_roles(self.dimension_columns, self.metric_columns)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "primary_key": self.primary_key,
            "date_column": self.date_column,
            "dimension_columns": list(self.dimension_columns),
            "metric_columns": list(self.metric_columns),
        }

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent)

    @classmethod
    def from_dict(cls, data: dict) -> DatasetProject:
        if not isinstance(data, dict):
            raise ConfigError("Config data must be a JSON object with project fields.")

        required_fields = ("name", "primary_key", "date_column")
        missing = [f for f in required_fields if f not in data]
        if missing:
            raise ConfigError(f"Config is missing required field(s): {', '.join(missing)}")

        for field_name in required_fields:
            if not isinstance(data[field_name], str):
                raise ConfigError(f"Config field {field_name!r} must be a string.")
        role_lists = {}
        for field_name in ("dimension_columns", "metric_columns"):
            value = data.get(field_name, [])
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ConfigError(f"Config field {field_name!r} must be a list of column names.")
            role_lists[field_name] = tuple(value)

        return cls(
            name=data["name"],
            primary_key=data["primary_key"],
            date_column=data["date_column"],
            dimension_columns=role_lists["dimension_columns"],
            metric_columns=role_lists["metric_columns"],
        )

    @classmethod
    def from_json(cls, text: str) -> DatasetProject:
        try:
            data = json.loads(text, parse_constant=_reject_json_constant)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Could not parse config JSON: {exc}") from exc
        return cls.from_dict(data)


def _reject_json_constant(name: str) -> float:
    raise ConfigError(f"Config JSON must not contain {name}.")


def _missing_columns(candidates: Sequence[str], available: set[str]) -> list[str]:
    """Return the subset of `candidates` not present in `available`."""
    return [c for c in candidates if c not in available]


def _validate_columns_exist(
    *,
    primary_key: str,
    date_column: str,
    dimension_columns: Sequence[str],
    metric_columns: Sequence[str],
    available_columns: Sequence[str],
) -> None:
    """Raise ConfigError if any selected column is missing from `available_columns`.

    Internal primitive shared by `create_dataset_project()` (validating a
    fresh selection) and `validate_against_schema()` (re-validating an
    existing DatasetProject, e.g. one loaded from JSON, against a
    possibly-different file's columns).
    """
    available = set(available_columns)
    missing: dict[str, list[str]] = {}

    for field_name, candidates in (
        ("primary_key", [primary_key]),
        ("date_column", [date_column]),
        ("dimension_columns", dimension_columns),
        ("metric_columns", metric_columns),
    ):
        bad = _missing_columns(candidates, available)
        if bad:
            missing[field_name] = bad

    if missing:
        details = "; ".join(f"{field_name}: {cols}" for field_name, cols in missing.items())
        raise ConfigError(
            f"The following selected column(s) are not present in the uploaded schema: {details}"
        )


def _validate_roles(dimension_columns: Sequence[str], metric_columns: Sequence[str]) -> None:
    """A column is listed once per role, and cannot be both a dimension and a
    metric: duplicates would produce duplicate findings and duplicate
    segment rows downstream (review finding L-4)."""
    for field_name, columns in (
        ("dimension_columns", dimension_columns),
        ("metric_columns", metric_columns),
    ):
        repeated = sorted({c for c in columns if list(columns).count(c) > 1})
        if repeated:
            raise ConfigError(f"{field_name} lists the same column more than once: {repeated}")
    both = sorted(set(dimension_columns) & set(metric_columns))
    if both:
        raise ConfigError(f"Column(s) cannot be both a dimension and a metric: {both}")


def create_dataset_project(
    *,
    name: str,
    primary_key: str,
    date_column: str,
    available_columns: Sequence[str],
    dimension_columns: Sequence[str] = (),
    metric_columns: Sequence[str] = (),
) -> DatasetProject:
    """Build a DatasetProject, validating every selected column against the
    uploaded file's inferred schema (`available_columns`) first.
    """
    _validate_columns_exist(
        primary_key=primary_key,
        date_column=date_column,
        dimension_columns=dimension_columns,
        metric_columns=metric_columns,
        available_columns=available_columns,
    )
    return DatasetProject(
        name=name,
        primary_key=primary_key,
        date_column=date_column,
        dimension_columns=tuple(dimension_columns),
        metric_columns=tuple(metric_columns),
    )


def validate_against_schema(project: DatasetProject, available_columns: Sequence[str]) -> None:
    """Re-validate an existing DatasetProject (e.g. one loaded from JSON)
    against a possibly-different uploaded file's schema.
    """
    _validate_columns_exist(
        primary_key=project.primary_key,
        date_column=project.date_column,
        dimension_columns=project.dimension_columns,
        metric_columns=project.metric_columns,
        available_columns=available_columns,
    )


def save_config(project: DatasetProject, path: str | Path) -> None:
    """Write a config to disk as JSON.

    Stand-in for real persistence — see the module docstring.
    """
    Path(path).write_text(project.to_json(), encoding="utf-8")


def load_config(path: str | Path) -> DatasetProject:
    """Read a config back from a JSON file written by `save_config`."""
    file_path = Path(path)
    if not file_path.exists():
        raise ConfigError(f"Config file not found: {file_path}")
    return DatasetProject.from_json(file_path.read_text(encoding="utf-8"))
