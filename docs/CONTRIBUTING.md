# Contributing to FilePulse

This currently covers one thing: **how to add a new rule type.** The
rules engine is built specifically so this is a small, mechanical change —
if you find yourself editing code outside the files listed below, stop and
re-read [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) §4 first, because
something's probably off.

If you want the *why* behind this design, read
[ADR-0002](adr/0002-rule-schema-design.md). This doc is deliberately just
the *how*.

## The five files you'll touch

| # | File | What you add |
|---|---|---|
| 1 | `app/core/rules/schema.py` | A `RuleType` enum member + a parameter validator |
| 2 | `app/core/rules/engine.py` | A SQL builder + a result interpreter |
| 3 | `app/ui/upload.py` | A label + a parameter widget builder |
| 4 | `tests/test_rules_schema.py`, `tests/test_rules_engine.py` | Valid/invalid + pass/fail/edge tests |
| 5 | `docs/adr/0002-rule-schema-design.md` | One row in the rule-type table |

Nothing else needs to change. In particular: **the dispatch loops in
`engine.py` and `upload.py` never branch on `rule_type`** — they look up
your new registry entries and call them. If you find yourself adding an
`if rule_type == RuleType.YOUR_NEW_TYPE:` anywhere, you're fighting the
pattern instead of using it.

## Worked example: adding `max_value`

FilePulse already has `min_value` (a column's values must be ≥ some
number). This walks through adding its natural counterpart, `max_value`
(≤ some number), showing the exact code at each step. Where a step mirrors
`min_value`, that's intentional — copy its shape and rename.

### Step 1 — Define the shape (`app/core/rules/schema.py`)

Add the enum member:

```python
class RuleType(str, Enum):
    ...
    MAX_VALUE = "max_value"
```

Write a parameter validator — a small function checking `parameters` has
the right keys/types. Mirror `_validate_min_value_parameters`:

```python
def _validate_max_value_parameters(parameters: dict[str, Any]) -> None:
    _require_keys(parameters, ("max_value",))
    _require_number(parameters, "max_value")
```

Register it in `_PARAMETER_VALIDATORS`:

```python
_PARAMETER_VALIDATORS: dict[RuleType, Callable[[dict[str, Any]], None]] = {
    ...
    RuleType.MAX_VALUE: _validate_max_value_parameters,
}
```

That's it for shape. `RuleDefinition(rule_id=..., column_name=...,
rule_type=RuleType.MAX_VALUE, parameters={"max_value": 100})` now
constructs and validates correctly — confirm with a quick REPL check
before moving on.

**If your rule type is dataset-level** (like `row_count_range` — no single
column, e.g. a total-file-size check), add it to `_DATASET_LEVEL_RULE_TYPES`
instead of expecting a `column_name`. Most rule types are column-scoped;
this is the exception, not the default.

### Step 2 — Implement evaluation (`app/core/rules/engine.py`)

Write the SQL builder. Mirror `_build_min_value_sql`, flipping the
comparison and using `MAX()` instead of `MIN()`:

```python
def _build_max_value_sql(rule: RuleDefinition) -> str:
    ident = quote_ident(rule.column_name)
    max_value = rule.parameters["max_value"]
    cast_expr = f"TRY_CAST({ident} AS DOUBLE)"
    return (
        "SELECT\n"
        f"    COUNT(*) FILTER (WHERE {cast_expr} > {max_value}) AS offending_row_count,\n"
        f"    MAX({cast_expr}) AS actual_max\n"
        "FROM dataset"
    )
```

Write the interpreter — turns the query result into a `RuleResult`. Mirror
`_interpret_min_value`:

```python
def _interpret_max_value(
    rule: RuleDefinition, values: dict[str, Any], df: pd.DataFrame
) -> RuleResult:
    offending = int(values["offending_row_count"])
    actual_max = values["actual_max"]
    max_value = rule.parameters["max_value"]
    description = f"value(s) above the maximum ({max_value})"

    if offending == 0:
        status = RuleStatus.PASS
        explanation = f"Column '{rule.column_name}' has no {description}."
    else:
        status = _status_for_violation(rule.severity)
        explanation = f"Column '{rule.column_name}' has {offending} row(s) with {description}."

    return RuleResult(
        rule_id=rule.rule_id,
        status=status,
        explanation=explanation,
        offending_row_count=offending,
        observed_value=str(actual_max) if actual_max is not None else None,
        expected_value=f"<= {max_value}",
        rule_type=rule.rule_type,
        column_name=rule.column_name,
        severity=rule.severity,
    )
```

Register both:

```python
_SQL_BUILDERS.update({RuleType.MAX_VALUE: _build_max_value_sql})
_RESULT_INTERPRETERS.update({RuleType.MAX_VALUE: _interpret_max_value})
```

(If your check doesn't need real SQL — like `column_presence` or
`expected_data_type` — register `_build_noop_sql` instead of writing your
own builder, and do your check in the interpreter using the `df` argument
directly. See ARCHITECTURE.md §4.2 for why both of those still go through
the SQL step even though they don't use the result.)

At this point `evaluate_rules()` fully supports your new type — write a
throwaway script or REPL session with a small DataFrame to sanity-check it
before writing formal tests.

### Step 3 — Wire into the UI (`app/ui/upload.py`)

Add a label:

```python
RULE_TYPE_LABELS: dict[RuleType, str] = {
    ...
    RuleType.MAX_VALUE: "Maximum value",
}
```

If it's column-scoped, give `_default_column_for_rule_type` a sensible
suggestion (or leave it out — it'll fall back to the first column):

```python
def _default_column_for_rule_type(rule_type, project):
    ...
    if rule_type in (RuleType.MIN_VALUE, RuleType.MAX_VALUE):
        return project.metric_columns[0] if project.metric_columns else None
```

Write the parameter widget builder — mirror `_params_min_value`:

```python
def _params_max_value(key_prefix: str, defaults: dict) -> dict:
    state_key = f"{key_prefix}_max_value"
    if "max_value" in defaults:
        st.session_state[state_key] = float(defaults["max_value"])
    else:
        st.session_state.setdefault(state_key, 100.0)
    value = st.number_input("Maximum value", key=state_key)
    return {"max_value": value}
```

Register it:

```python
_RULE_PARAM_WIDGETS: dict[RuleType, Callable[[str, dict], dict]] = {
    ...
    RuleType.MAX_VALUE: _params_max_value,
}
```

**On the `setdefault`-then-create-without-`value=` pattern**: every
parameter widget follows this shape, and it's not optional style — a keyed
Streamlit widget only honors its `value=` argument the *first* time that
key is created; ignoring this pattern breaks re-importing a saved rule
config after the widgets have already rendered once. Copy the shape
exactly; don't pass `value=`/`index=` directly to the widget call.

Finally, decide if this rule type should default to *enabled* when a user
first sees the rule checklist. `MIN_VALUE` defaults to **off** (no safe
universal threshold — the user has to decide what "minimum" means for
their data), so `MAX_VALUE` should too. If yours has a universally
reasonable default (like `uniqueness` on a primary key), add it to
`_DEFAULT_ENABLED_RULE_TYPES`; otherwise leave it out.

### Step 4 — Tests

**`tests/test_rules_schema.py`** — one valid construction, one missing-parameter
case, one wrong-type case (mirror the existing `test_min_value_*` tests).

**`tests/test_rules_engine.py`** — one passing case, one failing case, one
edge case (mirror `test_min_value_*`; for `max_value` the edge case is
"entirely null column passes," same reasoning as `min_value`'s). Assert on
`status`, `offending_row_count`, and — since Day 10 —
`observed_value`/`expected_value` too, not just status:

```python
def test_max_value_fails_when_some_values_above_maximum(con):
    df = pd.DataFrame({"price": [10, 500, 30]})
    rule = RuleDefinition(
        rule_id="m1", column_name="price", rule_type=RuleType.MAX_VALUE,
        parameters={"max_value": 100},
    )
    result = _evaluate_one(df, con, rule)
    assert result.status == RuleStatus.FAIL
    assert result.offending_row_count == 1
    assert result.observed_value == "500.0"
    assert result.expected_value == "<= 100"
```

Also add your new rule to the "all N rule types are evaluable" registry-
completeness test near the bottom of `test_rules_engine.py` (and the
analogous one in `tests/test_ui_upload.py` if it names specific rule
types) — it exists precisely to catch a rule type that's registered in one
place but not another.

Run `pytest` and confirm everything's still green before moving on.

### Step 5 — Update ADR-0002

Add one row to the rule-type table in
[`docs/adr/0002-rule-schema-design.md`](adr/0002-rule-schema-design.md):
`rule_type`, what it applies to, its parameters, what it checks. That
table is meant to stay the single source of truth for "what rule types
exist and what do they do" — don't let it drift from `schema.py`.

You do **not** need to touch `docs/ARCHITECTURE.md` unless the *pattern*
itself changed (e.g. a registry needed a new kind of function signature,
the way the interpreter signature grew a `df` parameter for
`expected_data_type` — see ARCHITECTURE.md §4.2). Adding a rule type that
fits the existing pattern is exactly what the pattern is for; it shouldn't
need architecture-doc changes.

## Checklist

- [ ] `RuleType` enum member added (`schema.py`)
- [ ] Parameter validator written + registered in `_PARAMETER_VALIDATORS`
- [ ] SQL builder (or `_build_noop_sql`) registered in `_SQL_BUILDERS`
- [ ] Interpreter registered in `_RESULT_INTERPRETERS`, returns all six
      `RuleResult` fields sensibly (`None` where genuinely not applicable)
- [ ] Label added to `RULE_TYPE_LABELS`
- [ ] Parameter widget builder registered in `_RULE_PARAM_WIDGETS`,
      following the `setdefault`-then-create-without-`value=` pattern
- [ ] Default-enabled decision made (added to `_DEFAULT_ENABLED_RULE_TYPES`
      only if there's a genuinely safe universal default)
- [ ] Schema tests: valid + invalid parameter shapes
- [ ] Engine tests: pass, fail, and one edge case, with
      `observed_value`/`expected_value` assertions
- [ ] Registry-completeness tests updated (now N rule types, not N-1)
- [ ] ADR-0002's rule-type table has a new row
- [ ] `pytest`, `ruff check .`, `black --check .` all clean

## Adding a drift check

Drift checks follow a smaller version of the same recipe (design in
[ARCHITECTURE.md §5](ARCHITECTURE.md)):

1. **Write the check as its own module** in `app/core/drift/` with a frozen
   result dataclass, a `has_drift` property, and a function taking either two
   `ProfileReport`s (if the profiler already has what you need) or the two
   DataFrames. Raise a `FilePulseError` subclass for invalid inputs. Follow
   the conventions in §5.3: thresholds are fractions, exactly-at-threshold is
   not drift, only compare what both sides have, sort collections.
2. **Test it on its own** with small hand-built inputs and hand-calculated
   expected values, including the boundary and the "nothing changed" case.
3. **Translate it in `pipeline.py`**: add a `DriftType`, a `_xxx_findings`
   function that turns your result into `DriftFinding`s (one per drifted
   item, one PASS if clean), and call it from `run_drift_checks`. Reuse the
   shared `Finding` fields; do not invent a new result shape.
4. **Add a pipeline test** in `tests/test_drift_pipeline.py`. The UI needs no
   change: `findings_view.py` renders any `Finding`.
5. **Validate it**: add a seeded problem it should catch (and make sure the
   clean control month still produces no finding) in
   `scripts/make_validation_data.py`, record expected-vs-actual in
   `docs/validation-log.md`, and add a regression test.

## Continuous integration

Every push to `main` and every pull request runs `.github/workflows/ci.yml`:

- **Pre-commit** (ruff, black, whitespace/line-ending hygiene) over the whole repo.
- **Tests with coverage** on three setups: Python 3.13 with the newest dependencies on Linux and on Windows, and Python 3.10 with the *oldest* versions `pyproject.toml` allows (`--resolution lowest-direct`, plus `ci/constraints-min.txt` for numpy). Coverage must stay at or above 95%.

If the oldest-versions job fails, either the code uses something newer than a declared minimum (raise that minimum in `pyproject.toml`) or it should be changed to work on the older version. Reproduce locally with `uv pip install --resolution lowest-direct -c ci/constraints-min.txt -e ".[dev]"`.
