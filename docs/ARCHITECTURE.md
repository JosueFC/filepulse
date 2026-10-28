# FilePulse Architecture

This document describes how FilePulse is put together as of
`v0.3-drift-detection`: the core/ui split, how data moves through the app
from upload to profiling to rule evaluation to baseline comparison, why
DuckDB — not pandas — does the analytical work, how the rules engine's
registry pattern is structured, and how drift detection is built on top of
the same pieces. It is the map of the whole analysis engine (profiler +
rules + drift); the *why* behind individual decisions lives in the ADRs
indexed in §6.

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
│   ├── findings.py      # Finding / CheckStatus: the result shape shared by
│   │                    #   rule results and drift findings (§5.1)
│   ├── normalize.py     # canonical_text(): comparable text for any column
│   ├── report.py        # build_report(): the unified Report (§5.7)
│   ├── report_export.py # render_html(): the Report as one HTML file
│   ├── rules/
│   │   ├── schema.py     # RuleDefinition: the shape of a rule (ADR-0002)
│   │   ├── engine.py      # evaluate_rules(): runs rules via DuckDB
│   │   └── result.py      # RuleResult: a Finding with rule-specific fields
│   └── drift/
│       ├── schema_drift.py        # added / removed columns, type changes
│       ├── null_drift.py          # per-column null-rate movement
│       ├── volume_drift.py        # row-count change
│       ├── cardinality_drift.py   # new / disappeared dimension values
│       ├── distribution_drift.py  # KS test + effect-size guard (ADR-0003)
│       ├── segment_contribution.py# where a metric's change came from
│       └── pipeline.py            # run_drift_checks(): the whole suite
└── ui/       # Streamlit pages. Thin — calls into core, renders results.
    ├── upload.py         # Upload -> configure -> profile -> rules page
    ├── compare.py        # "Compare to baseline" section of that page
    ├── report.py         # The combined report screen + HTML download
    ├── run_state.py      # Fingerprints: keep a result only while it still matches
    └── findings_view.py  # Shared rendering of any Finding, Markdown-escaped
```

`ui` depends on `core`; `core` never imports `streamlit`. This is enforced by
convention and checked by a test (`tests/test_smoke.py`) that parses every file under
`app/core` and fails if any imports `streamlit`.

**Why this matters** is covered in full in
[ADR-0001](adr/0001-separate-core-from-ui.md); the short version:

- **Testability.** Every function in `core` is a plain Python function you
  can call from `pytest` with a DataFrame and some arguments — no Streamlit
  runtime, no session state, no widget mocking. The large majority of the
  200-plus tests as of this writing exercise `core` behavior directly; a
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

## 2. Data flow: upload → config → profiler → rules → drift

The Streamlit page (`app/ui/upload.py`) is a linear pipeline. Each stage
only proceeds once the previous one has succeeded, and each stage is a thin
wrapper around one `core` function. The first three stages are covered
here; the fourth (rules) and fifth (drift) get their own sections (§4, §5)
since they have more moving parts worth explaining on their own.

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

Nothing in this pipeline is Streamlit-specific. `app/ui/upload.py` is widget
wiring only — file uploaders, selectboxes, the rule parameter widgets,
`st.dataframe`/`st.metric` calls, and `try/except` blocks around each `core`
call to turn `FilePulseError` subclasses into `st.error()` messages (it has
grown to roughly 550 lines, almost all of it the eight rule-type widgets).
All of the actual logic — and nearly all of the test coverage — lives in
`core`.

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

(Since Day 16 `RuleResult` is a subclass of the shared `Finding` base in
`app/core/findings.py`, which it shares with drift — see §5.1. The fields
described here are unchanged.)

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

## 5. Drift detection: comparing a dataset to its baseline

Rules ask "does this dataset satisfy a stated expectation?". Drift asks a
different question: "how is this dataset different from an earlier one?"
Both are answered by the same machinery shape — pure `core` functions, DuckDB
for the heavy lifting, a formal result type, a thin UI — so drift reuses §2's
profiler and §4's conventions rather than inventing new ones.

### 5.1 Data flow

```
 baseline CSV ─┐                            ┌─ schema_drift ──────┐
               ├─ profile_dataset ──────────┼─ null_drift          │
 current CSV  ─┘   (ProfileReport x2)       └─ volume_drift        │
       │                                                           ├──> list[DriftFinding]
       ├── cardinality_drift  (DuckDB: distinct values per dim)   │
       ├── distribution_drift (KS test on each metric column)     │
       └── segment_contribution (SUM per segment, baseline vs     │
              current)  -- only for metrics that need explaining ─┘
```

`pipeline.run_drift_checks(baseline_df, current_df, project, config)` is
the single entry point. The checks fall into two families, and the split
shows in their inputs:

| Family | Checks | Compares | Why |
|---|---|---|---|
| Profile-based | schema, null-rate, volume | two `ProfileReport`s | the profiler already computed everything needed; the comparison is pure arithmetic with no data access |
| Data-based | cardinality, distribution, segment contribution | the two DataFrames | they need values, not summaries (distinct sets, whole distributions, grouped sums) |

Each check lives in its own module with its own small frozen result
dataclass (`SchemaDriftResult`, `NullDriftResult`, ...), a `has_drift`
property, and its own tests. The pipeline's only job is orchestration and
translation of those per-check results into one shape.

### 5.2 One result shape for rules *and* drift

`app/core/findings.py` defines `CheckStatus` (pass / warning / fail) and a
base dataclass `Finding` (status, explanation, observed/expected strings,
column). `RuleResult` (rules) and `DriftFinding` (drift) subclass it and add
only what is specific to them — `rule_id`, `offending_row_count`,
`rule_type`, `severity` versus `finding_id`, `drift_type`. `RuleStatus` is
kept as an alias of `CheckStatus`. All fields are keyword-only so subclasses
can add required fields freely.

Because both kinds of result *are* `Finding`s, anything that displays or (in
future) exports results accepts a `Finding`: `app/ui/findings_view.py`
renders both rule results and drift findings, so one function decides what a
verdict looks like and the two reports cannot drift apart visually.

### 5.3 Conventions that make the checks consistent

- **Thresholds are fractions (0.1 = 10%).** A value *exactly at* the
  threshold is not flagged; only strictly exceeding it is. Changes are
  judged in both directions (a drop and a rise are both drift). Null-rate
  and volume use this; distribution uses a p-value plus an effect-size
  floor (below).
- **Comparison is over what is common.** A column present on only one side
  is schema drift's business; null, cardinality and distribution checks
  skip it rather than fail. The pipeline narrows the project to the columns
  each dataset really has (`_profile_tolerantly`), so a missing primary key
  or metric becomes a finding, not an exception.
- **Output is deterministic.** Collections are sorted (columns, values,
  segments) so results diff cleanly run to run. Ties in segment ordering are
  broken by magnitude, then direction, then label, so identical data gives an
  identical top segment whatever the row order (review M-3).
- **Values are normalised before comparison.** Cardinality and segment
  contribution compare `canonical_text(...)` (`app/core/normalize.py`), so an
  integer column that pandas turned into floats because of one blank still
  reads `1`, not `1.0`.
- **Thresholds tolerate float noise.** Comparisons against a threshold allow
  an epsilon of 1e-9, so "exactly at the threshold" does not depend on where
  on the 0-1 scale the change happens.
- **A check that cannot run says so.** Cardinality, distribution and segment
  contribution are guarded: if one raises a recoverable error (e.g. a text
  value in a numeric column) the pipeline emits a WARNING "Could not run the
  X check: ..." and carries on, instead of aborting the whole report. Threshold
  mistakes still raise.
- **Findings, not silence.** Each check emits one finding per drifted item;
  a check that found nothing emits a single PASS finding ("checked, clean").
  A check that cannot apply (no dimension or metric columns configured)
  emits nothing.
- **Severity policy.** Removed columns and type changes are FAIL (they break
  downstream consumers), except integer<->float flips and a column that was
  empty on one side, which are WARNING (review M-8); every other drift is WARNING. There is no
  per-check severity configuration yet.
- **Statistical drift needs both gates.** Distribution drift is flagged only
  when the KS p-value is below `alpha` (0.05) *and* the KS statistic exceeds
  a practical effect-size floor (0.07). A p-value alone fires on trivially
  small differences in large datasets; see ADR-0003 for the reasoning and
  the Day 17 re-tuning.

### 5.4 Segment contribution: from "something moved" to "where"

`segment_contribution.analyze_segment_contribution` sums a metric per
combination of dimension values in each dataset, joins the two sides (a
segment missing from one side counts as 0), and expresses each segment's
change as a share of the total change, so output reads "71% of the decline
came from Store 14 / Furniture". The total is the sum of the per-segment changes
(computed with `math.fsum`), so the shares sum to 100% up to floating-point
rounding (tests verify this identity and the shares against hand-calculated
values). When the net change is negligible next to the gross movement
(`REDISTRIBUTION_RATIO`, 5%), the result is flagged `is_redistribution` and
reported as "redistributed between segments with almost no net change" rather
than as percentages of a near-zero denominator (review H-3).

Raw shares answer "where did the change happen?", not "what is unusual?": a
large segment that grew in step with the total tops the ranking just by being
large. So each segment also carries `expected_change` (its baseline times the
overall growth rate) and `excess_change` (actual minus expected; the excesses of
all segments sum to 0). The finding's second sentence names the segment with
the largest excess, and says so when the raw top segment is merely "moving in
line with the overall trend". A segment with no baseline has no growth rate and
is described as a new segment; with a zero baseline total no adjustment is made.

The pipeline runs it only where it explains something: for each metric whose
distribution drifted, and for every metric when row volume drifted.
Segments are all combinations of the configured dimension columns, so
dimensions that are functionally dependent (e.g. `region` fully determined
by `store`) make labels longer without changing the numbers.

### 5.5 Known gaps (from the Day 17 validation)

`docs/validation-log.md` records a run against seeded problems with a clean
control month. The suite found 6 of 7 seeded problems with no false
positives on the control. The gap: a shift confined to one small segment
(about 4.5% of rows) is within normal noise at the aggregate level — total
revenue moves about 6% against natural month-to-month swings of 3% on
average and 9% at worst — so neither distribution drift nor the
volume-or-distribution trigger for segment contribution sees it. Closing it
needs a per-segment comparison, which is not built; a regression test pins
today's behaviour so closing the gap is a deliberate change.

### 5.6 UI

`app/ui/compare.py` adds the "Compare to baseline" section beneath the rule
results: the file loaded on the page is *current*, the user uploads a
baseline, and the unified findings are kept in `st.session_state` together with
a *fingerprint* of everything they were computed from (`app/ui/run_state.py`:
current file, baseline file, config, thresholds). A stored report is shown only
while the fingerprint still matches; otherwise the page says it is out of date.
Rule results work the same way (review C-1). Text from the data is
Markdown-escaped before it is rendered (`findings_view.escape_markdown`, M-7),
and file loading and profiling are cached on the file bytes (M-9). Null-rate and volume
thresholds are adjustable there; the statistical thresholds use the tuned
defaults in `DriftConfig`.

### 5.7 The unified report

`app/core/report.py` assembles one `Report` from the profile, the rule results
and the drift findings: an overall verdict (the worst status of any check), a
plain-language headline ("Needs attention: 2 problems and 1 warning found in 9
checks."), counts, and two sections (data quality checks; changes since the
baseline), each ordered worst-first. A section whose checks were never run is
kept and marked "not run" rather than dropped, so absence is never mistaken for a
pass. `app/ui/report.py` only lays this out: verdict and counts first, what needs
attention next, passed checks and the technical numbers collapsed. The same
`Report` is what the HTML export (Day 21) renders, so the screen and the export
cannot say different things. `app/core/report_export.py` turns the same `Report` into one self-contained HTML
file (inline CSS, no scripts or external resources, every data-derived string
escaped); `tests/test_report_export.py` builds a report from fixture data through
the real rules engine and drift pipeline and asserts the key content is present.
Rule and drift label dictionaries live in `report.py` and are shared with the
other views.

Only results that still match the file on screen enter the report (section 5.6);
stale ones are left out with a visible note.

## 6. Decision records, and how they fit together

| ADR | Decision | Where it shows up |
|---|---|---|
| [0001](adr/0001-separate-core-from-ui.md) | `core` is pure logic, `ui` is a thin Streamlit layer; dependency is one-way | everything — §1; also why drift and rules have no `st.` calls |
| [0002](adr/0002-rule-schema-design.md) | Rules are data (validated pydantic `RuleDefinition`s), not code; the engine dispatches by registry; results are a formal `RuleResult` | §4; its Day 16 update records the move to the shared `Finding` base |
| [0003](adr/0003-distribution-drift-effect-size.md) | Distribution drift = KS significance AND a practical effect-size floor, using `D` itself as the effect size | §5.3; its Day 17 update records the default moving 0.10 -> 0.07 |

The ADRs agree with each other and with this document on the points that
cross them: results are plain data shaped by a frozen dataclass; analytical
code never imports Streamlit (0001, restated in 0002 and 0003); thresholds
are fractions with strict-exceed semantics (0002's `null_rate_threshold`
rule and the drift modules share the convention); and the same
"small named function behind a registry/dispatch" idiom appears wherever
there are several of something (§4.2). Where a later change touched an
earlier ADR, the earlier ADR carries a dated "Update" section rather than
being rewritten, so the history of a decision stays readable.

## Where this stands at `v0.3-drift-detection`

- File upload with schema inference: done (`ingestion.py`, `ui/upload.py`).
- Column-role configuration with JSON export/import: done (`config.py`).
  JSON is explicitly a stand-in for real persistence — see README's
  "Known Limitations."
- DuckDB-backed profiling report: done (`profiler.py`), surfaced in the UI
  with visible SQL.
- Rules engine, all eight rule types (`rules/schema.py`, `rules/engine.py`,
  `rules/result.py`), wired into the UI with enable/disable, adjustable
  thresholds, and Pass/Warning/Fail results, plus a JSON export/import
  round-trip for rule configuration. See §4 and
  [`docs/CONTRIBUTING.md`](CONTRIBUTING.md) for extending it.
- Drift detection: schema, null-rate, volume, cardinality, distribution and
  segment contribution, runnable as one call and shown in a "Compare to
  baseline" view in the same Pass/Warning/Fail shape as rule results
  (§5). Defaults tuned and validated against seeded-problem and clean
  datasets (`docs/validation-log.md`).
- Not yet built: a report exporter (a future consumer of `Finding`s, not
  implemented), per-segment drift detection (the §5.5 gap), anomaly
  scoring, multi-file support, and any database-backed persistence layer —
  baselines are re-uploaded each session. All are future direction, not
  regressions.
