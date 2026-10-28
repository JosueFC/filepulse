# FilePulse Architecture

This document describes how FilePulse is put together as of `v0.2-rules-engine`:
the core/ui split, how data moves through the app from upload to profiling
to rule evaluation, why DuckDB — not pandas — does the analytical work, and
how the rules engine's registry pattern is structured.

## 1. The `core` / `ui` split

The codebase is divided into two packages with a one-directional dependency:

```
app/
├── core/     # Pure Python + SQL. No Streamlit imports, ever.
│   ├── errors.py       # Shared FilePulseError base exception
│   ├── ingestion.py     # CSV loading + schema inference
│   ├── config.py        # DatasetProject: column-role configuration
│   ├── profiler.py      # DuckDB-backed profiling
│   ├── sql_utils.py     # Shared SQL helpers (quote_ident, execute_and_map)
│   └── rules/
│       ├── schema.py     # RuleDefinition: the shape of a rule (ADR-0002)
│       ├── engine.py      # evaluate_rules(): runs rules via DuckDB
│       └── result.py      # RuleResult / RuleStatus: the shape of an outcome
└── ui/       # Streamlit pages. Thin — calls into core, renders results.
    ├── home.py
    └── upload.py         # Upload -> configure -> profile -> rules, one page
```

`ui` depends on `core`; `core` never imports `streamlit`. This is enforced by
convention and checked by a smoke test (`tests/test_smoke.py`) that asserts
none of the `app.core` modules reference Streamlit at import time.

**Why this matters** is covered in full in
[ADR-0001](adr/0001-separate-core-from-ui.md); the short version:

- **Testability.** Every function in `core` is a plain Python function you
  can call from `pytest` with a DataFrame and some arguments — no Streamlit
  runtime, no session state, no widget mocking. The large majority of the
  120 tests as of this writing exercise `core` behavior directly; a
  handful are top-level package smoke tests and UI-level `AppTest` checks
  (`tests/test_ui_upload.py`) that drive the Streamlit page itself.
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

## 2. Data flow: upload → config → profiler → rules

The Streamlit page (`app/ui/upload.py`) is a linear pipeline. Each stage
only proceeds once the previous one has succeeded, and each stage is a thin
wrapper around one `core` function. The first three stages are covered
here; the fourth (rules) gets its own section below (§4) since it has more
moving parts worth explaining on their own.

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

## 4. The rules engine: schema, evaluation, results

Rules are FilePulse's data-quality layer: "this column must be unique,"
"this date shouldn't be more than 30 days stale," and so on. They live in
`app/core/rules/` as three modules, each with one job:

```
app/core/rules/
├── schema.py    # What a rule IS (RuleDefinition) — shape only, no evaluation.
├── engine.py     # How a rule is EVALUATED against a DataFrame.
└── result.py      # What an evaluation OUTCOME looks like (RuleResult).
```

This mirrors the upload → config → profile split in miniature: a data
shape, a pure-function evaluator, and a result shape, each independently
testable. See [ADR-0002](adr/0002-rule-schema-design.md) for the full
reasoning behind representing rules as data in the first place, and for
two "Update" sections documenting how the design actually evolved as
evaluation was built (Days 7–8) and as results were formalized (Day 10).

### 4.1 RuleDefinition — the shape of a rule

`schema.py` defines `RuleDefinition`, a pydantic model with `rule_id`,
`column_name`, `rule_type` (an eight-member `RuleType` enum), `parameters`
(a JSON-shaped dict whose valid keys depend on `rule_type`), and
`severity`. Unlike `DatasetProject` (a plain dataclass), `RuleDefinition`
uses pydantic — ADR-0002 explains why: rules are more likely to arrive as
raw external JSON, and their parameter validation is more conditional
("this rule type requires *these* keys") than a dataclass's `__post_init__`
comfortably expresses.

### 4.2 The registry pattern — the same idiom, four times over

Every rule-type-specific piece of logic in this codebase is dispatched
through a `dict[RuleType, some_function]` rather than an `if`/`elif` chain.
This pattern appears four times, each slightly adapted to its layer:

| Where | Registry | Maps `RuleType` to... |
|---|---|---|
| `schema.py` | `_PARAMETER_VALIDATORS` | a function checking `parameters` has the right shape |
| `engine.py` | `_SQL_BUILDERS` | a function returning the SQL to evaluate the rule |
| `engine.py` | `_RESULT_INTERPRETERS` | a function turning a SQL result into a `RuleResult` |
| `upload.py` | `_RULE_PARAM_WIDGETS` | a function rendering that rule type's parameter widget(s) |

The payoff: **adding a rule type never means editing existing rule types'
code.** Each registry entry is self-contained; the dispatching code (the
loop in `evaluate_rules`, the widget loop in `upload.py`) never branches on
`rule_type` itself — it just looks up the right function and calls it. See
[`docs/CONTRIBUTING.md`](CONTRIBUTING.md) for the concrete, step-by-step
checklist this enables: adding rule type #9 touches four small functions
and four registry entries, not the shape of any existing code.

Two consequences worth calling out because they weren't obvious up front:

- **Not every rule type needs real SQL.** `column_presence`'s entire job —
  "does this column exist" — is already answered by a check that runs
  before *any* rule-type-specific code, for every column-scoped rule
  (`_evaluate_single_rule` in `engine.py`). `expected_data_type` needs the
  DataFrame directly (it reuses `ingestion.infer_column_type()` rather than
  re-implementing type inference in SQL) rather than a query result. Both
  still register a trivial no-op query (`_build_noop_sql`) in
  `_SQL_BUILDERS`, purely so the evaluation loop's shape — build SQL, run
  it, interpret it — stays uniform across all eight rule types. The
  alternative (some rule types skipping the SQL step) would mean a
  conditional in the dispatch loop itself, exactly what this pattern exists
  to avoid.
- **The interpreter signature carries the source DataFrame,** not just the
  SQL result — added specifically for `expected_data_type`'s reuse of
  `infer_column_type()`. Every other interpreter simply ignores that third
  argument. A registry can grow its function signature once, uniformly,
  without becoming a special case anywhere.

### 4.3 RuleResult — the shape of an outcome

`result.py` defines `RuleResult`: `rule_id`, `status` (`pass` / `warning` /
`fail`), `explanation` (human-readable), and — added on Day 10 —
`offending_row_count`, `observed_value`, and `expected_value`.
`observed_value`/`expected_value` are always pre-formatted strings
(`"33.3%"`, `"2024-01-19 (942 day(s) old)"`, `"integer"`), specifically so
a consumer can display them without knowing each rule type's own
formatting rules — the same reasoning that put SQL text on
`ProfileReport.sql_statements` in §3: a formal, inspectable shape beats an
opaque one. `RuleResult` lives in its own module rather than inside
`engine.py` because it's a shared contract, not an engine implementation
detail — the Streamlit UI already consumes it directly, and it's the
shape a future report exporter is expected to consume too.

Every rule violation's `status` is derived from the rule's configured
`severity` via one function, `_status_for_violation()`: `error` severity
produces `fail`; both `warning` and `info` produce `warning` (there's no
separate "info" status in this three-value vocabulary). A satisfied rule
is always `pass`, regardless of severity.

### 4.4 End-to-end: from UI config to rendered result

```
 app/ui/upload.py                    app/core/rules/
 ────────────────                    ───────────────
 8 expanders, one per RuleType  -->  RuleDefinition(...)   [schema.py]
 (checkbox, column picker,           per enabled rule type
 parameter widgets, severity)

 "Run rules" clicked            -->  evaluate_rules(df, con, rules)
                                      [engine.py]
                                      -> list[RuleResult]

 st.success/warning/error       <--  RuleResult.status/explanation/
 per result, plus observed/          offending_row_count/observed_value/
 expected when both present          expected_value          [result.py]
```

`evaluate_rules()` takes the DataFrame and a DuckDB connection as
arguments rather than creating its own (unlike `profile_dataset()`, which
manages its own connection internally) — the UI creates a short-lived
connection per "Run rules" click, evaluates, and closes it, the same
request/response shape as a single button click elsewhere on the page.

Rule *configuration* — which rule types are enabled, with which parameters
— persists through the same JSON-export/import stand-in pattern
`DatasetProject` established in §2: `rules_to_json()`/`rules_from_json()`
in `schema.py` round-trip a `list[RuleDefinition]` to/from JSON, downloaded
and re-uploaded by the user exactly like a dataset config. There is still
no database-backed persistence for rules, same as for dataset projects —
see README's "Known Limitations."

## 5. Drift detection: one pipeline, one result shape

Day 12-15 added individual drift checks (`app/core/drift/`): schema, null
rate, volume, cardinality, distribution (KS test with an effect-size
guard, ADR-0003) and segment contribution. Day 16 puts them behind one call:

```python
findings = run_drift_checks(baseline_df, current_df, project, DriftConfig())
```

`app/core/drift/pipeline.py` profiles both datasets, runs the checks and
returns a flat `list[DriftFinding]`.

### 5.1 One result shape for rules *and* drift

`app/core/findings.py` defines `CheckStatus` (pass / warning / fail) and a
base dataclass `Finding` (status, explanation, observed/expected strings,
column). `RuleResult` and `DriftFinding` subclass it and add only what is
specific to them (`rule_id`/`offending_row_count`/`rule_type`/`severity`
vs. `finding_id`/`drift_type`). `RuleStatus` remains as an alias of
`CheckStatus`. The UI renders both through `app/ui/findings_view.py`, so
there is a single place that decides what a verdict looks like.

### 5.2 Pipeline conventions

- Each check emits one finding per drifted item; a clean check emits one
  PASS finding. A check that cannot apply (no dimensions / metrics
  configured) emits nothing.
- Severity policy: removed columns and type changes are FAIL; everything
  else that drifted is WARNING.
- Segment contribution explains a metric only when there is something to
  explain: for metrics whose distribution drifted, or for every metric if
  row volume drifted.
- Columns the project names but a dataset lacks do not crash profiling
  (`_profile_tolerantly`); they surface as schema findings.

### 5.3 UI

`app/ui/compare.py` adds the "Compare to baseline" section beneath the
rule results: the loaded file is *current*, the user uploads the
baseline, and the unified report is stored in `st.session_state`.

## Where this stands at `v0.2-rules-engine`

- File upload with schema inference: done (`ingestion.py`, `ui/upload.py`).
- Column-role configuration with JSON export/import: done (`config.py`).
  JSON is explicitly a stand-in for real persistence — see README's
  "Known Limitations."
- DuckDB-backed profiling report: done (`profiler.py`), surfaced in the UI
  with visible SQL.
- Rules engine, all eight rule types (`rules/schema.py`, `rules/engine.py`,
  `rules/result.py`), wired into the UI with enable/disable, adjustable
  thresholds, and Pass/Warning/Fail results — including a JSON
  export/import round-trip for rule configuration, mirroring the dataset
  config pattern. See §4 above and
  [`docs/CONTRIBUTING.md`](CONTRIBUTING.md) for extending it.
- Not yet built: a report exporter (mentioned as a future `RuleResult`
  consumer in §4.3, not implemented), drift detection, anomaly scoring,
  multi-file support, and any database-backed persistence layer — all
  still stand-ins or future direction, not regressions.
