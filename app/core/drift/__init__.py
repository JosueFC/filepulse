"""Drift detection: comparing two ProfileReports (baseline vs. current) to
surface schema changes and null-rate shifts between profiling runs.

Both modules here take a `baseline: ProfileReport` and a
`current: ProfileReport` (see app.core.profiler) and return a frozen
result dataclass describing what changed — pure comparison logic, no
DuckDB, no DataFrame access, no Streamlit imports. See docs/adr/0001.
"""
