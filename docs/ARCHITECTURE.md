# FilePulse Architecture

This document describes how FilePulse is put together as of `v0.1-profiler`:
the core/ui split, how data moves through the app from upload to profiling,
and why DuckDB — not pandas — does the analytical work.

## 1. The `core` / `ui` split

The codebase is divided into two packages with a one-directional dependency:

```
app/
├── core/     # Pure Python + SQL. No Streamlit imports, ever.
│   ├── errors.py       # Shared FilePulseError base exception
│   ├── ingestion.py     # CSV loading + schema inference
│   ├── config.py        # DatasetProject: column-role configuration
│   └── profiler.py      # DuckDB-backed profiling
└── ui/       # Streamlit pages. Thin — calls into core, renders results.
    ├── home.py
    └── upload.py         # Upload -> configure -> profile, in one page
```

`ui` depends on `core`; `core` never imports `streamlit`. This is enforced by
convention and checked by a smoke test (`tests/test_smoke.py`) that asserts
none of the `app.core` modules reference Streamlit at import time.

**Why this matters** is covered in full in
[ADR-0001](adr/0001-separate-core-from-ui.md); the short version:

- **Testability.** Every function in `core` is a plain Python function you
  can call from `pytest` with a DataFrame and some arguments — no Streamlit
  runtime, no session state, no widget mocking. 39 of the 41 tests as of
  this writing exercise `core` behavior directly; the remaining two are
  top-level package smoke tests.
- **Reuse.** The same `load_csv()`, `create_dataset_project()`, and
  `profile_dataset()` functions that power the Streamlit page could equally
  be called from a notebook, a script, or (eventually) a scheduled job,
  without dragging in a UI framework.
- **Safety.** A UI tweak — reordering widgets, changing a label — cannot
  silently change an analytical result, because the analytical result is
  computed somewhere else entirely, with its own tests.

Within `core`, each module has one job and knows nothing about the others'
internals — `ingestion.py` doesn't know `config.py` exists; `config.py`
doesn't know `profiler.py` exists. The only internal coupling is
`profiler.py` importing `config.py`'s `DatasetProject` and
`validate_against_schema` (see §2) — a deliberate, narrow dependency, not a
web of cross-imports. All three modules' errors (`IngestionError`,
`ConfigError`) share a common `FilePulseError` base defined in `errors.py`,
so calling code can catch broadly (`except FilePulseError`) or precisely
(`except IngestionError`) depending on what it needs.

## 2. Data flow: upload → config → profiler

The Streamlit page (`app/ui/upload.py`) is a linear pipeline. Each stage
only proceeds once the previous one has succeeded, and each stage is a thin
wrapper around one `core` function:

```
 ┌──────────────┐     ┌───────────────────────┐     ┌────────────────────┐
 │   1. Upload    │ --> │   2. Configure        │ --> │   3. Profile        │
 │  ingestion.py  │     │      config.py         │     │    profiler.py      │
 └──────────────┘     └───────────────────────┘     └────────────────────┘
  load_csv(source)      create_dataset_project(       profile_dataset(df,
    -> (DataFrame,         name, primary_key,           project)
        [ColumnSchema])     date_column,                 -> ProfileReport
                            dimension_columns,
                            metric_columns,
                            available_columns)
                          -> DatasetProject
```

**Stage 1 — Upload (`ingestion.load_csv`).** Takes a path or file-like
buffer, validates it (non-empty, parseable, a detectable delimiter),
and returns a `(DataFrame, list[ColumnSchema])` pair. `ColumnSchema` records
one inferred type per column — `boolean` / `integer` / `float` / `date` /
`string` — using a conservative rule: a column only gets a non-string type
if *every* non-empty value parses cleanly as that type. Real files are
messy, and a wrong-but-confident type is worse than a safe fallback to
`string`.

**Stage 2 — Configure (`config.create_dataset_project`).** The user (via
the UI) picks which column is the primary key, which is the date column,
and which columns are dimensions vs. metrics. `create_dataset_project()`
validates every selection against the column names actually present in the
uploaded file (reusing the same validation the UI later calls again when a
saved JSON config is re-imported against a *different* file — see
`validate_against_schema()`). The result is a frozen `DatasetProject`
that Stage 3 depends on for column roles.

**Stage 3 — Profile (`profiler.profile_dataset`).** Takes the DataFrame from
Stage 1 and the `DatasetProject` from Stage 2, re-validates the config
against the DataFrame one more time (defense in depth — `profile_dataset()`
doesn't trust its caller to have validated already), and runs a set of
DuckDB queries to compute row/column counts, per-column null and distinct
stats, numeric summaries for metric columns, primary-key duplicate counts,
and date-column min/max. The result is a `ProfileReport` with the computed
stats and — importantly — the exact SQL text used to compute them
(`ProfileReport.sql_statements`), which the UI renders in an expander so the
numbers are never a black box.

Nothing in this pipeline is Streamlit-specific. `app/ui/upload.py` itself is
under 200 lines of widget wiring: file uploaders, selectboxes, a couple of
`st.dataframe`/`st.metric` calls, and `try/except` blocks around each `core`
call to turn `FilePulseError` subclasses into `st.error()` messages. All of
the actual logic — and all of the test coverage — lives in `core`.

## 3. Why DuckDB, not pure pandas

`profiler.py` computes its stats with DuckDB SQL run against an in-memory
connection (`con.register("dataset", df)`), not with pandas method calls
like `.isnull().sum()` or `.groupby().size()`. A few reasons drove that:

- **The stats are naturally relational.** "Count rows where a key appears
  more than once" is a `GROUP BY ... HAVING` clause; "the running occurrence
  count of each key" is a window function
  (`COUNT(*) OVER (PARTITION BY key)`); "aggregate stats with one bad-row
  exclusion" is `COUNT(*) FILTER (WHERE ...)`. Pandas can express all of
  these, but as chained method calls that are harder to read at a glance
  than the equivalent SQL, and easier to get subtly wrong (e.g. forgetting
  `dropna()` in one spot but not another). SQL is often just the more
  legible tool for "aggregate this data along these dimensions."
- **The queries are inspectable.** Because each stat is a SQL string built
  by a small, named function, `ProfileReport.sql_statements` can hand that
  exact text to the UI. A user (or a reviewer) can see precisely what ran —
  "oh, the null rate is nulls divided by total row count, computed by this
  query" — rather than trusting an opaque pandas call chain. This
  transparency was an explicit goal for Day 4 and is much cheaper to
  provide with SQL text than with pandas code.
- **DuckDB is already a project dependency and fits the roadmap.**
  FilePulse's stated purpose (see README) is to use DuckDB as its
  analytical engine going forward — for larger files, multi-file joins, and
  eventually querying data that doesn't fit comfortably in memory as a
  single pandas DataFrame. Writing the profiler in DuckDB SQL now means the
  same query patterns extend naturally later (e.g. profiling a DuckDB view
  over several files) instead of needing a rewrite when the data no longer
  fits pandas' single-DataFrame model.
- **pandas still does the parts pandas is good at.** `ingestion.py`
  deliberately stays on pandas for CSV parsing and dtype inference — pandas'
  `read_csv` and `pd.to_numeric`/`pd.to_datetime` coercion are the right
  tools for messy, row-oriented text parsing. DuckDB takes over once there's
  a clean, in-memory DataFrame to aggregate over. Each library is used where
  it's strongest rather than picking one tool for the whole pipeline.

One deliberate defensive choice worth calling out: `profiler.py` uses
`TRY_CAST` (to `DOUBLE` for metrics, to `DATE` for the date column) rather
than a bare `CAST`. Because `ingestion.py` only *infers* a type — it doesn't
coerce the DataFrame's actual pandas dtype — a "metric" column could still
technically be object-dtype if pandas' own read_csv inference didn't fully
agree with FilePulse's schema inference. `TRY_CAST` treats any value that
doesn't fit as `NULL` rather than raising, consistent with how the rest of
the profiler already treats missing data.

## Where this stands at `v0.1-profiler`

- File upload with schema inference: done (`ingestion.py`, `ui/upload.py`).
- Column-role configuration with JSON export/import: done (`config.py`).
  JSON is explicitly a stand-in for real persistence — see README's
  "Known Limitations."
- DuckDB-backed profiling report: done (`profiler.py`), surfaced in the UI
  with visible SQL.
- Not yet built: drift detection, anomaly scoring, and multi-file support —
  all mentioned in the README's project description as future direction,
  none implemented yet.
