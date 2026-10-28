"""Value normalization shared by the drift checks that compare categories.

pandas changes a column's dtype depending on what is in it: an integer
column with one blank cell becomes float64, so the same store id is read as
``1`` in one file and ``1.0`` in the next. Compared as text those are
different values, and one blank cell then reports every id as both "new" and
"gone" (review finding H-2). Likewise a dimension that is integer in one file
and text in the other cannot be joined in SQL (H-4).

`canonical_text` gives every dimension value one stable text form, so the same
logical value compares equal whatever dtype it arrived in. Missing values stay
missing (None). Pure Python/pandas - no Streamlit imports (ADR-0001).
"""

from __future__ import annotations

import pandas as pd


def _canonical(value: object) -> str | None:
    if pd.isna(value):
        return None
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def canonical_text(series: pd.Series) -> pd.Series:
    """Return `series` as text (object dtype): integral floats lose their
    ".0", everything else is `str()`, and missing values become None."""
    return series.map(_canonical).astype(object)
