"""Drift detection: comparing a baseline dataset to a current one.

Six checks, each in its own module with its own small frozen result type:
schema, null-rate, volume (these three compare two ProfileReports, see
app.core.profiler), and cardinality, distribution and segment contribution
(these compare the DataFrames themselves). `pipeline.run_drift_checks` runs
them all and returns one list of `DriftFinding`s, in the same shape as rule
results (app.core.findings). Pure comparison logic - no Streamlit imports.
See docs/adr/0001 and docs/ARCHITECTURE.md section 5.
"""
