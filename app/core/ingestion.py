"""CSV ingestion and schema inference.

Pure Python + pandas logic — no Streamlit imports. See docs/adr/0001 for why
that boundary matters: everything here must be testable and reusable outside
the Streamlit runtime.
"""

from __future__ import annotations

import contextlib
import csv
import io
from dataclasses import dataclass
from pathlib import Path
from typing import Union

import pandas as pd

from app.core.errors import FilePulseError

# Anything that can supply CSV text: a path, or a file-like object (a plain
# buffer, io.BytesIO/io.StringIO, or Streamlit's UploadedFile, which exposes
# the same .read()/.seek() interface).
Source = Union[str, Path, "io.IOBase"]

SUPPORTED_TYPES = ("boolean", "integer", "float", "date", "string")

_TRUE_VALUES = {"true", "t", "yes", "y"}
_FALSE_VALUES = {"false", "f", "no", "n"}
_BOOLEAN_VALUES = _TRUE_VALUES | _FALSE_VALUES

_CANDIDATE_DELIMITERS = ",;\t|"

# pandas' default "treat as missing" tokens, minus "NA": it is a real value
# (country code for Namibia, "North America", ...) far more often than a
# missing-data marker in the files this tool is meant for.
_NA_TOKENS = [
    "",
    "#N/A",
    "#N/A N/A",
    "#NA",
    "-1.#IND",
    "-1.#QNAN",
    "-NaN",
    "-nan",
    "1.#IND",
    "1.#QNAN",
    "<NA>",
    "N/A",
    "NULL",
    "NaN",
    "None",
    "n/a",
    "nan",
    "null",
]

# How many values to try before parsing a whole column as dates: one failure
# in the sample is enough to know the column is not a date column.
_DATE_PROBE_SIZE = 200


class IngestionError(FilePulseError):
    """Raised when a file cannot be read, parsed, or validated as a CSV."""


@dataclass(frozen=True)
class ColumnSchema:
    """The inferred schema for a single column."""

    name: str
    inferred_type: str  # one of SUPPORTED_TYPES


def load_csv(
    source: Source, *, delimiter: str | None = None
) -> tuple[pd.DataFrame, list[ColumnSchema]]:
    """Load a CSV from a path or file-like buffer and infer its schema.

    Args:
        source: A file path (str/Path) or a file-like object supporting
            .read() (e.g. io.StringIO, io.BytesIO, or a Streamlit
            UploadedFile).
        delimiter: Force a specific delimiter instead of auto-detecting one.

    Returns:
        A tuple of (DataFrame, list of ColumnSchema), one entry per column
        in file order.

    Raises:
        IngestionError: if the file is missing, empty, has no parseable
            rows, or has an inconsistent/undetectable delimiter.
    """
    text = _read_raw_text(source)

    if not text.strip():
        raise IngestionError(
            "The file is empty. Please upload a CSV with a header row and " "at least one data row."
        )

    detected_delimiter = delimiter or _sniff_delimiter(text)
    _check_header_names(text, detected_delimiter)

    try:
        df = pd.read_csv(
            io.StringIO(text),
            sep=detected_delimiter,
            engine="python",
            keep_default_na=False,
            na_values=_NA_TOKENS,
        )
    except pd.errors.EmptyDataError as exc:
        raise IngestionError("No columns found — the file has no header row.") from exc
    except pd.errors.ParserError as exc:
        raise IngestionError(
            f"Could not parse the file as CSV using delimiter {detected_delimiter!r}. "
            f"Every row must have the same number of fields. Details: {exc}"
        ) from exc

    if df.shape[1] == 0:
        raise IngestionError("No columns found in the file.")
    if df.shape[0] == 0:
        raise IngestionError("The file has a header row but no data rows.")

    df.columns = [str(c).strip() for c in df.columns]

    schema = [
        ColumnSchema(name=column, inferred_type=infer_column_type(df[column]))
        for column in df.columns
    ]

    return df, schema


def schema_to_dataframe(schema: list[ColumnSchema]) -> pd.DataFrame:
    """Convert a schema list into a display-friendly two-column DataFrame."""
    return pd.DataFrame(
        {
            "column": [col.name for col in schema],
            "inferred_type": [col.inferred_type for col in schema],
        }
    )


def _read_raw_text(source: Source) -> str:
    """Read the full text content of `source`, whether a path or a buffer."""
    if isinstance(source, str | Path):
        path = Path(source)
        if not path.exists():
            raise IngestionError(f"File not found: {path}")
        raw_bytes = path.read_bytes()
    else:
        if hasattr(source, "seek"):
            with contextlib.suppress(OSError, ValueError):
                source.seek(0)
        raw = source.read()
        raw_bytes = raw.encode("utf-8") if isinstance(raw, str) else raw

    if b"\x00" in raw_bytes:
        raise IngestionError(
            "The file contains NUL bytes, so it is not a plain-text CSV (it may be a "
            "binary or spreadsheet file renamed to .csv). Export it again as CSV."
        )

    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise IngestionError(
            "File is not valid UTF-8 text. If it came from Excel, use Save As -> "
            f"'CSV UTF-8 (Comma delimited)' and upload that. Details: {exc}"
        ) from exc


def _check_header_names(text: str, delimiter: str) -> None:
    """Reject headers that would make two columns indistinguishable.

    Checked on the raw header row, before pandas gets a chance to quietly
    rename an exact duplicate to "sales.1". Names are compared ignoring
    surrounding spaces *and* case, because DuckDB resolves identifiers
    case-insensitively: columns "Sales" and "sales" would silently read the
    same data in every profile, rule and drift query (review finding H-6).
    """
    header = next(csv.reader(io.StringIO(text), delimiter=delimiter), [])
    groups: dict[str, list[str]] = {}
    for name in header:
        groups.setdefault(name.strip().casefold(), []).append(name.strip())
    clashes = [names for names in groups.values() if len(names) > 1]
    if clashes:
        described = "; ".join(" / ".join(repr(n) for n in names) for names in clashes)
        raise IngestionError(
            "Duplicate column names (names are compared ignoring case and surrounding "
            f"spaces): {described}. Rename them so every column is distinct."
        )


def _sniff_delimiter(text: str) -> str:
    """Detect the delimiter from the first few lines, or raise a clear error.

    A file whose header contains none of the candidate delimiters is a
    single-column file, which is valid: it falls back to a comma.
    """
    first_line = text.lstrip("\ufeff").splitlines()[0] if text.strip() else ""
    if not any(d in first_line for d in _CANDIDATE_DELIMITERS):
        return ","
    sample = "\n".join(text.splitlines()[:20])
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=_CANDIDATE_DELIMITERS)
        return dialect.delimiter
    except csv.Error as exc:
        raise IngestionError(
            "Could not detect a consistent delimiter. Ensure the file is a "
            "well-formed CSV using a single delimiter throughout (comma, "
            f"semicolon, tab, or pipe). Details: {exc}"
        ) from exc


def infer_column_type(series: pd.Series) -> str:
    """Infer a single column's type: boolean, integer, float, date, or string.

    A column is only assigned a non-string type if *every* non-empty value
    parses cleanly as that type. Any mix of valid and invalid values (e.g.
    numbers alongside free text, or a malformed date) falls back to
    "string" rather than raising — real-world CSVs are messy, and losing
    rows silently would be worse than a conservative type.

    Public (not module-private) because app.core.rules.engine's
    `expected_data_type` rule reuses this directly rather than
    re-implementing the same inference rules in SQL.
    """
    non_null = series.dropna().astype(str).str.strip()
    non_null = non_null[non_null != ""]

    if non_null.empty:
        return "string"

    lowered = non_null.str.lower()
    if lowered.isin(_BOOLEAN_VALUES).all():
        return "boolean"

    numeric = pd.to_numeric(non_null, errors="coerce")
    if numeric.notna().all():
        is_whole_number = (numeric % 1 == 0).all()
        return "integer" if is_whole_number else "float"

    probe = pd.to_datetime(non_null.iloc[:_DATE_PROBE_SIZE], errors="coerce", format="mixed")
    if probe.isna().any():
        return "string"

    parsed_dates = pd.to_datetime(non_null, errors="coerce", format="mixed")
    if parsed_dates.notna().all():
        return "date"

    return "string"
