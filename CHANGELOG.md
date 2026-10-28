# Changelog

All notable changes to FilePulse, newest first. Versions match the git tags.

## 1.0.0 (`v1.0-mvp`)

First release meant for real use.

### Added
- Hosting: root entry point `streamlit_app.py`, `requirements.txt`, upload-size cap (`.streamlit/config.toml`), deployment steps in the README.
- Continuous integration: pre-commit and the full test suite on every push and pull request, on Python 3.13 (Linux and Windows) and on Python 3.10 with the oldest supported dependency versions; coverage floor of 95% (currently 99%, UI included).
- Edge-case tests for malformed and awkward files and data, and for every error message the page can show.

### Changed
- Errors on unreadable files are specific and actionable (for example, how to re-save an Excel file as UTF-8). Files containing NUL bytes are rejected as not being text.
- Infinite values are left out of profile statistics and drift checks; a blank segment reads "(blank)".
- The date column now defaults to the first column that actually holds dates, the page warns when the chosen column is not dates, and the date-freshness rule is no longer switched on by default for a file without dates (found while testing the hosted app on a file with no date column).
- Removed the unused `scikit-learn` dependency; raised the declared minimum Streamlit to 1.60.

## 0.4 (`v0.4-reporting`)

### Added
- **Unified report**: one Pass / Warning / Fail verdict in plain language, counts, problems first, passed checks and technical numbers collapsed, and a note for any part that has not been run.
- **HTML export** of the report: one self-contained file with no scripts or external resources, every value from the data escaped.
- Several rules of the same type (for example not-null on three columns) in the rule editor.

### Changed
- Segment contribution now separates "large" from "unusual": each segment is compared with what it would have done had it moved with the overall total.
- Results (rules, baseline comparison) are bound to the file, configuration, rules, baseline and thresholds that produced them and are marked out of date when any of these change.
- Imported rule files seed the editor once, so edits are no longer overwritten; rules naming a missing column produce a warning instead of being re-pointed.
- Text from the data is escaped wherever it is displayed; file loading and profiling are cached.

### Fixed
- The 22 findings of the independent review of v0.3 (see `docs/review-response-v0.3.md`), including non-numeric metrics, integer/float comparison of category values, unstable "percent of change" figures, case-colliding column names, float rounding at thresholds, and dates in the future.

## 0.3 (`v0.3-drift-detection`)

### Added
- **Drift detection** against a baseline file: schema, null rate, row volume, category values (cardinality), metric distribution (KS test with an effect-size guard), and segment contribution, all in one call, shown in the same result shape as rules.
- "Compare to baseline" view.
- Threshold validation against seeded-problem and clean-control datasets (`docs/validation-log.md`).

## 0.2 (`v0.2-rules-engine`)

### Added
- **Data quality rules engine**: uniqueness, not-null, minimum value, maximum date age, null-rate threshold, column presence, expected data type, row-count range; each returns a verdict, an explanation and observed-versus-expected values.
- Rule editor in the UI with JSON import and export of the rule set.
- Registry pattern for rule types (see `docs/CONTRIBUTING.md`).

## 0.1 (`v0.1-profiler`)

### Added
- CSV upload with delimiter detection and column type inference.
- Dataset project configuration (primary key, date, dimensions, metrics) with validation and JSON import/export.
- DuckDB-backed profiler: row and column counts, null and distinct counts, metric statistics, duplicate primary keys, date range.
- Project scaffold: `core` / `ui` separation (ADR-0001), pre-commit with ruff and black, pytest.
