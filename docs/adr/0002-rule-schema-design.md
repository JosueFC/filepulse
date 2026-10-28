# ADR-0002: Rule schema design — rules as data, not code

- **Status**: Accepted
- **Date**: 2026-08-05
- **Deciders**: FilePulse maintainers

## Context

FilePulse's next milestone is data quality checks: "does this column have
nulls it shouldn't," "is this primary key actually unique," "is this date
column stale," and so on. The straightforward way to build this is a
Python function per check, called from wherever it's needed — a
`check_not_null(df, column)` here, a `check_uniqueness(df, column)` there.

That approach breaks down quickly for exactly the reason FilePulse exists
in the first place (see the README's "Why"): every new check is a code
change, every dataset needing a slightly different set of checks needs its
own conditional branching, and there is no way for someone who isn't
editing Python to define, inspect, or change what's being checked. A
"rule" — which column, what condition, how strict — is really a small,
self-contained piece of configuration. Configuration should be data.

This ADR covers the *shape* of that data — what a rule looks like — not how
it gets evaluated. Evaluation is deliberately a separate, later concern
(see "What this ADR does not cover" below).

## Decision

A rule is represented by `RuleDefinition`, a pydantic model in
`app/core/rules/schema.py`, with these fields:

| Field         | Type                    | Meaning                                                                 |
|---------------|-------------------------|--------------------------------------------------------------------------|
| `rule_id`     | `str`                   | A unique identifier for this rule.                                       |
| `column_name` | `str \| None`           | The column this rule applies to. `None` only for dataset-level rules.    |
| `rule_type`   | `RuleType` (enum)       | Which kind of check this is.                                             |
| `parameters`  | `dict[str, Any]` (JSON) | Rule-type-specific parameters, e.g. `{"min_value": 0}`.                  |
| `severity`    | `RuleSeverity` (enum)   | How seriously a violation should be treated. Defaults to `error`.        |

### Rule types planned for this milestone

| `rule_type`           | Applies to      | Parameters                                    | Checks (once evaluation exists)                                  |
|------------------------|-----------------|------------------------------------------------|--------------------------------------------------------------------|
| `uniqueness`            | column          | none                                            | Every value in the column is distinct.                             |
| `not_null`              | column          | none                                            | The column has no null values.                                     |
| `min_value`             | column          | `min_value` (number)                            | Every value in the column is ≥ `min_value`.                        |
| `max_date_age`          | column          | `max_age_days` (positive number)                | The most recent date in the column is within `max_age_days` of today. |
| `null_rate_threshold`   | column          | `max_null_rate` (number, 0–1)                   | The column's null rate does not exceed `max_null_rate`.            |
| `column_presence`       | column          | none                                            | The named column exists in the dataset at all.                     |
| `expected_data_type`    | column          | `expected_type` (one of the inferred type labels) | The column's inferred type (see `ingestion.py`) matches `expected_type`. |
| `row_count_range`       | dataset (no column) | `min_rows` and/or `max_rows` (at least one)  | The dataset's row count falls within the given bounds.             |

`row_count_range` is the one dataset-level rule type in this set — a row
count isn't a property of any single column — so it's the one case where
`column_name` must be `None` rather than required. `RuleDefinition`
validates this both ways: a column-scoped rule type without a
`column_name` is rejected, and `row_count_range` *with* a `column_name` is
also rejected, rather than silently ignoring it. A rule that looks
plausible but doesn't mean what its author intended is worse than one that
fails to construct at all.

### Severity

Three levels — `info`, `warning`, `error` — recorded on every rule from the
start, even though nothing consumes it yet. This is a small, low-risk field
to add now and an awkward one to retrofit later (it would mean migrating
every already-stored rule definition). Once evaluation exists, severity is
expected to decide things like whether a violation blocks a report from
being marked "clean" versus just being flagged.

### Parameter validation

`parameters` is a generic JSON object (`dict[str, Any]`), matching how a
rule will actually be stored — as a JSON blob, whether that's a file today
or a database row later (see "What this ADR does not cover" for why it
isn't a typed field per rule type). But a generic dict is also where rule
definitions most easily go wrong: a typo'd key, a string where a number was
expected, an out-of-range threshold. `RuleDefinition` validates the
*shape* of `parameters` per `rule_type` — required keys present, correct
types, sane ranges (e.g. `max_null_rate` between 0 and 1) — via a small
dispatch table (`_PARAMETER_VALIDATORS`) mapping each `RuleType` to one
independent validator function. Adding a ninth rule type later means adding
one function and one dict entry, not touching the other eight. This is the
same "small named function behind a registry" pattern already used for the
SQL builders in `profiler.py` — deliberately consistent with how the rest
of `core` is organized.

This is shape validation, not evaluation: `RuleDefinition` checks that a
`min_value` rule actually carries a numeric `min_value` parameter. It does
not — and at this milestone, cannot — check that the column named actually
exists, or that any row's value is ≥ that minimum. That happens later,
against an actual DataFrame.

### Why pydantic here, not a dataclass

`app/core/config.py` (Day 3) uses a plain frozen dataclass with hand-written
`__post_init__` validation and hand-written `to_json`/`from_json` methods.
`RuleDefinition` uses pydantic instead, for two reasons specific to rules:

- **The validation surface is bigger and more data-shaped.** A
  `DatasetProject` has four simple string/tuple fields. A `RuleDefinition`
  has a polymorphic `parameters` dict whose valid shape depends on another
  field's value — exactly the kind of nested, conditional validation
  pydantic is built for, versus hand-rolled `if` chains in `__post_init__`.
- **Rules are more likely to arrive as raw external data.** A
  `DatasetProject` is normally built by the UI calling
  `create_dataset_project()` with real Python arguments. A `RuleDefinition`
  is more likely to be loaded wholesale from a JSON file, a future API
  payload, or a future database row — pydantic's `model_validate_json()`
  and structured `ValidationError` (naming exactly which field and why)
  are a better fit for validating data arriving from outside the program
  than a hand-written `from_dict`.

This is a deliberate inconsistency, not an oversight: `config.py` stays on
dataclasses (no reason to introduce a new dependency for a simpler shape),
and `rules/schema.py` uses pydantic because this particular shape benefits
from it. Both remain pure Python — no Streamlit imports either way (ADR-0001
still applies).

## Why rules as data, rather than hardcoded logic

- **New rule types don't require touching existing code.** Adding a rule
  type is: one `RuleType` enum member, one parameter-validator function, one
  dispatch-table entry. Nothing about `uniqueness` or `not_null` changes
  when `expected_data_type` is added. Compare to a
  `check_expected_data_type(df, column, expected_type)` function that has
  to be threaded into every call site that currently calls
  `check_not_null` and friends.
- **Rule sets can vary per dataset without branching Python code.** A
  finance dataset and a marketing dataset will want different rules. With
  rules as data, that's a different list of `RuleDefinition` objects (or,
  once persistence exists, a different set of database rows) — not a
  different code path.
- **Rules can eventually be authored outside Python.** A JSON blob is
  something a config file, a future admin UI, or a database row can hold
  equally well. None of those are true of a Python `if` statement. This
  mirrors the same reasoning `config.py` already established for
  `DatasetProject` (Day 3) — FilePulse's config surfaces are consistently
  data, not code, and rules extend that pattern rather than breaking it.
- **Rules are inspectable and diffable.** A list of `RuleDefinition`
  objects (or their JSON) can be logged, displayed in the UI, version
  controlled, or diffed between two runs. A Python function's logic can't
  be inspected that way without reading source.

## What this ADR does not cover

Deliberately out of scope for this milestone, to keep `RuleDefinition`
focused on *shape*:

- **Evaluation.** ~~There is no code anywhere that takes a `RuleDefinition`
  and a DataFrame/DuckDB connection and produces a pass/fail result. That's
  the next milestone~~ — **update, Days 7–8: this is now built.** See
  "Update (Days 7–8): rule evaluation" below for what changed and, in
  particular, whether the registry pattern anticipated here held up
  unchanged (short answer: yes, with one addition).
- **Rule collections.** There's no `RuleSet` container, and so no
  validation of `rule_id` uniqueness *across* a set of rules (only that a
  single rule's own `rule_id` isn't blank). A collection type — and what it
  means for two rules to conflict or duplicate — is easier to design once
  there's evaluation logic to motivate its shape.
- **Persistence.** Like `DatasetProject` (see README's "Known
  Limitations"), rules don't have a storage layer yet. `RuleDefinition`
  gets pydantic's `model_dump_json()`/`model_validate_json()` for free,
  which covers the same JSON-round-trip stand-in role `config.py` built by
  hand — but there's still no database or file-based rule store wired up.

## Update (Days 7–8): rule evaluation

Evaluation now exists: `app/core/rules/engine.py`'s `evaluate_rules(df, con,
rules)` takes a DataFrame, a DuckDB connection, and a list of
`RuleDefinition`s, and returns one `RuleResult` (status `pass` / `warning`
/ `fail`, a human-readable explanation, and an offending row count where
that concept applies — see "Update (Day 10)" below for the full, formalized
shape) per rule. All eight rule types from the table above are
implemented — four on Day 7 (`uniqueness`, `not_null`, `min_value`,
`max_date_age`), the remaining four on Day 8 (`null_rate_threshold`,
`column_presence`, `expected_data_type`, `row_count_range`).

**The registry pattern anticipated above held, with one addition.** Each
rule type's SQL is still generated by its own small function, dispatched
from a `rule_type -> function` registry (mirroring `_PARAMETER_VALIDATORS`
above) rather than `if`/`elif` branches, and a second registry does the
same for turning a query result into a `RuleResult`. The evaluation loop
itself never branches on `rule_type` — it looks up both registries and
calls whatever it finds. Adding a ninth rule type is still "one SQL-builder
function, one interpreter function (or reuse an existing one), two
dict entries," exactly as predicted.

The one real addition: **the result-interpreter function signature grew a
third parameter**, the source DataFrame itself, alongside the rule and the
raw query result. This was needed for `expected_data_type`, which checks a
column's inferred type against `parameters["expected_type"]` — and rather
than re-implementing the boolean/integer/float/date/string inference rules
a second time in SQL, its interpreter calls
`app.core.ingestion.infer_column_type()` directly (now a public function;
it was `ingestion._infer_column_type` before Day 8). Reusing tested,
existing Python logic beat duplicating it in DuckDB dialect. Every other
interpreter simply ignores the new parameter — it's additive, not a
breaking change to the seven that didn't need it.

Two rule types — `column_presence` and `expected_data_type` — don't need a
real DuckDB query at all:

- `column_presence`'s entire job is "does this column exist," which the
  engine already answers for *every* column-scoped rule type via a
  missing-column check that runs before any rule-type-specific code (a
  rule whose column doesn't exist in the given DataFrame is reported as a
  violation, not a crash — the same "stale config against a new file"
  situation `config.validate_against_schema` handles). By the time
  `column_presence`'s own code runs at all, the column is already known to
  exist, so there's nothing left to check — it unconditionally returns
  `pass`.
- `expected_data_type` needs the DataFrame directly (see above), not a SQL
  result.

Both still return a trivial, always-succeeding query (`SELECT 1 AS noop`)
from their SQL-builder slot in the registry, purely so the dispatch loop
never has to know or special-case which rule types "really" use their SQL
result and which don't. The alternative — some rule types skipping the SQL
step entirely — would have meant a conditional in the evaluation loop
itself ("if this rule type needs SQL, build and run it; otherwise don't"),
which is precisely the kind of per-type branching this whole design is
meant to avoid. A one-line no-op query was a small price for keeping the
pipeline shape uniform across all eight rule types.

`null_rate_threshold` and `row_count_range` needed no accommodation beyond
their own SQL-builder and interpreter functions — the same shape as the
original four.

## Update (Day 10): RuleResult formalized, moved to its own module

`RuleResult` (and its `RuleStatus` enum) originally lived inside
`engine.py`, right alongside the code that produces it. Day 10 split both
out into `app/core/rules/result.py`, and added two fields:
`observed_value` and `expected_value` — both pre-formatted strings (e.g.
`"33.3%"`, `"2024-01-19 (942 day(s) old)"`, `"integer"`) representing what
was actually found versus what the rule required. `offending_row_count`,
`observed_value`, and `expected_value` are each `None` where a rule type
doesn't have a meaningful value to report (a dataset-level check has no
per-row count; a rule that failed because its column is entirely missing
has nothing to observe).

Two reasons for the module split:

- **`RuleResult` is a data contract, not an engine implementation detail.**
  The UI already consumes it directly; a future report exporter is
  expected to as well (see the module's own docstring). Importing a shared
  contract from a small, focused module — the same reasoning that put
  `FilePulseError` in its own `errors.py` on Day 5 — is cleaner than
  importing it from a module that also contains all the SQL-building and
  dispatch logic that happens to produce it.
- **One consistent shape everywhere results are produced.** Every
  interpreter function in `engine.py` returns a `RuleResult` built the same
  way; nothing outside `engine.py` constructs one. A quick audit
  (`grep -rn "RuleResult("`) confirms the only call sites are `engine.py`'s
  eight interpreters (plus the missing-column short-circuit) and
  `result.py`'s own tests — the UI only ever reads fields off results it's
  handed, never shapes its own.

`min_value` gained its own dedicated interpreter as part of this
(previously it reused the same `_interpret_offending_row_count` helper as
`uniqueness`/`not_null`), because it's the one rule type where
`observed_value` isn't just the offending count restated — it's the actual
minimum value found in the column, which meant enriching its SQL query
(`_build_min_value_sql`) to also compute `MIN()` alongside the existing
offending-row count.

## Update (Day 16): RuleResult now builds on a shared `Finding` base

Drift detection (ADR-0003, `app/core/drift/`) needed the same kind of
result — a verdict, an explanation, an observed-vs-expected pair — as rules
already had. Rather than copy `RuleResult`, the common fields moved to
`Finding` and `CheckStatus` in `app/core/findings.py`; `RuleResult` keeps
its Day 10 contract (`rule_id`, `status`, `explanation`,
`offending_row_count`, `observed_value`, `expected_value`, `rule_type`,
`column_name`, `severity`) and simply subclasses `Finding`. `RuleStatus` in
`result.py` is an alias of `CheckStatus`, so existing imports and comparisons
are unchanged, and all `RuleResult` fields are keyword-only (every call site
already used keywords). Nothing about rules-as-data, the registry dispatch,
or severity-to-status mapping changed.

## Alternatives considered

- **A typed pydantic model per rule type, combined via a discriminated
  union on `rule_type`.** More strongly typed — `MinValueRule.min_value`
  as a real `float` field with `Field(...)` constraints, instead of a dict
  key checked by hand. Rejected for this milestone because it works against
  the "rules as data" framing this ADR is arguing for: a generic JSON
  `parameters` blob is what actually gets stored and transmitted, and a full
  class hierarchy of parameter models is closer to the "one code path per
  rule type" problem this design is trying to avoid. Worth revisiting if
  the parameter shapes grow complex enough that hand-written validators
  become unwieldy.
- **Hardcoded check functions, one per rule type, no schema at all.**
  Simplest to write for a fixed, small set of checks. Rejected for the
  reasons in "Why rules as data" above — it doesn't scale past this
  milestone's eight rule types, and provides no way to configure which
  rules apply to which dataset without editing code.
