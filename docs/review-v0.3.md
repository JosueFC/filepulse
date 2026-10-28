# Independent review: FilePulse `v0.3-drift-detection`

Reviewer: independent (no prior context, did not write this code). Read-only review; no code was changed.

## 1. Verdict

Not yet: the analytical core is cleanly structured and its arithmetic is correct on clean, well-typed input, but realistic input produces plausible-looking wrong results (the previous file's rule results shown under a new file's name, a "no negative sales" rule passing on `"$-1,200.50"`, every store ID reported as both new and gone because of one blank cell, a "top contributor" share of 34,267,283,183,999,388%). The drift suite also crashes on the schema changes it exists to report (a metric turning into text, a dimension changing type), and no current test would catch any of this. Fix C-1, H-1 to H-6 and the error-handling contract (the five changes in §5) first, because a reporting layer built on today's `Finding`s would turn each of these into a confidently worded document sent to a client.

### Review setup and `pytest` result

- The working tree matches the tag `v0.3-drift-detection` (HEAD = `786e4b8`). All 58 "modified" files differ only in CRLF line endings (`git diff --ignore-cr-at-eol --quiet` succeeds).
- The bundled `.venv` is a partial Windows venv (no pandas, duckdb or streamlit), so I built a Linux venv: Python 3.13, pandas 3.1.0, duckdb 2.0.0, scipy 1.18.1, pydantic 2.14.1, pytest 9.1.0.
- `pytest` passes or fails depending on the Streamlit version installed (see L-5):

| Streamlit | Result |
|---|---|
| 1.60.0 – 1.66.1 (current) | **219 passed** |
| 1.56.0 – 1.59.x | 217 passed, 2 failed (`AppTest` has no `download_button`; `_widget_state` error) |
| 1.45.1 – 1.54.0 | 211 passed, 8 failed |

All reproductions below were run with Streamlit 1.66.1, where the suite is green.

## 2. Findings table

| ID | Severity | Area | Summary |
|---|---|---|---|
| C-1 | Critical | UI state | Rule results and drift findings stay on screen after a different file, a different baseline or different thresholds are loaded; a test asserts this behaviour |
| H-1 | High | Silent failure | Non-numeric metric columns (`$1,200.50`): `min_value` silently PASSes, profiler stats silently become `None`, drift suite crashes (reproduced on the project's own seeded data) |
| H-2 | High | Correctness | Cardinality drift stringifies values from pandas dtypes: one blank in an integer dimension reports every value as new *and* disappeared |
| H-3 | High | Correctness | Segment contribution divides by a net change that is floating-point noise: "offsetting 34267283183999388% of it" on data whose net change is exactly 0.00 |
| H-4 | High | Robustness | Drift suite crashes (`BinderException`) when a dimension column's type differs between baseline and current |
| H-5 | High | Silent failure / UI | An imported rule naming a column the file lacks is silently re-pointed at the first column and PASSes |
| H-6 | High | Correctness / SQL | Columns differing only by case (`Sales`, `sales`) are resolved to the same column by DuckDB, so stats and rules report on the wrong column |
| M-1 | Medium | Correctness (threshold) | Null-rate drift at exactly the threshold is flagged or not depending on float rounding (30→40% flagged, 20→30% not) |
| M-2 | Medium | Correctness | `max_date_age`: non-ISO dates give "no valid dates" FAIL although typed `date`; one future-dated row makes stale data PASS indefinitely |
| M-3 | Medium | Determinism | Segment ordering on ties depends on row order; reported top segment changes between runs on identical data |
| M-4 | Medium | UI state | After importing a rule config, every rule widget is reset to the imported values on every rerun; edits are silently discarded |
| M-5 | Medium | Design / SOW | UI holds one rule per rule type; "Loaded 2 rule(s)" then only 1 runs; SOW §2.4 "not-null on key/dimension columns" can't be expressed |
| M-6 | Medium | Security / robustness | JSON imports trust their input: NaN/Infinity accepted (crash, or a rule that can never fail), wrong types crash or are mis-parsed, thresholds silently rounded |
| M-7 | Medium | Security | CSV values, column names and file names are rendered as Markdown: live external images (beacon fired) and clickable links inside verdict banners |
| M-8 | Medium | Correctness / design | Schema drift raises FAIL (the "removed column" severity) for benign inference flips: one value with cents, an empty column getting filled |
| M-9 | Medium | Robustness | No caching; a 36 MB file costs ~31 s (load + profile) on *every* widget click; free-text columns take 9 s each to type-infer; 875 MB peak |
| M-10 | Medium | Test quality | The ADR-0001 enforcement test cannot fail: `import streamlit as st` in `app/core` leaves all 219 tests green |
| M-11 | Medium | Robustness | Headers that collide after `.strip()` crash ingestion with `AttributeError`; exact duplicates are silently renamed `sales.1` |
| L-1 | Low | Ingestion | Single-column CSV rejected; country code `NA` becomes null; `1/2`, `May`, `12-01` typed as `date` |
| L-2 | Low | Rules | `uniqueness` (and profiler PK duplicates) counts NULL keys as duplicates |
| L-3 | Low | Robustness | No cardinality guard on dimensions: a 41k-character banner on a *clean* month when an ID-like column is a dimension |
| L-4 | Low | Design | Overlapping or duplicate column roles accepted; `finding_id` not unique (`distribution:ok` vs a metric named `ok`) |
| L-5 | Low | Build | `streamlit>=1.35` floor is wrong (tests need ≥1.60, app ≥1.56); no lock file, so `pytest` outcome depends on install date |
| L-6 | Low | Docs / tests | Broken ADR-0001 links; ARCHITECTURE claims contradicted by code; regression-test oracle is not independent for NULL dimensions |

## 3. Detailed findings

### 3.0 How to run the reproductions

All snippets run from the repo root with the venv active: `python - <<'EOF' ... EOF`. UI snippets (C-1, H-5, M-4, M-5, M-6b) need this AppTest helper prepended:

```python
from streamlit.testing.v1 import AppTest
APP = "app/ui/upload.py"
def page(csv: bytes):
    at = AppTest.from_file(APP); at.run(timeout=30)
    at.file_uploader[0].set_value(("a.csv", csv, "text/csv")); at.run(timeout=30)
    next(s for s in at.selectbox if s.label == "Primary key column").set_value("order_id")
    next(s for s in at.selectbox if s.label == "Date column").set_value("order_date"); at.run(timeout=30)
    next(b for b in at.button if b.label == "Build config").click(); at.run(timeout=30)
    return at
def click(at, label): next(b for b in at.button if b.label == label).click(); at.run(timeout=30)
def banners(at, needle): return [e.value for e in [*at.success, *at.warning, *at.error] if needle in e.value]
```

---

### C-1 (Critical): Results are shown for a file, baseline or settings they no longer match

**Where:**
- `app/ui/upload.py:337-347`: results are invalidated only when the config fails `validate_against_schema`.
- `app/ui/upload.py:75-79`: `_clear_results` is called only on "Build config" or a schema mismatch.
- `app/ui/upload.py:539`: stored results are rendered unconditionally.
- `app/ui/compare.py:59-60, 85`: drift findings are cleared only when the baseline uploader is emptied.

**What is wrong:** `rule_results` and `drift_findings` in `st.session_state` carry no record of which file, rule set or thresholds produced them. ARCHITECTURE §5.6 says they are "cleared whenever the file or config changes". In fact they are cleared only when the new file *lacks* a configured column.

The SOW workflow is "the user manually re-uploads the current file each period" (SOW §4): same columns, new data. That is exactly the case that keeps stale results.

**Failing scenarios:**
1. Run rules on January, then upload February (same columns, unique keys). Banner: "Loaded **b.csv**". Rule result still says "FAIL: 2 row(s) with duplicate value(s)". Expected: no results, or results marked stale.
2. Compare against baseline 1, then swap in baseline 2 and set the volume threshold to 500%. The report is unchanged and still reads "beyond the ±10.0% threshold". Expected: the report cleared or marked stale.
3. Change any rule threshold or severity after "Run rules". The old verdict stays.

**Test quality:** `tests/test_ui_upload.py:111` (`test_rule_results_persist_across_an_unrelated_rerun`) changes the uniqueness rule's *severity* and asserts the rendered results are identical. That severity change is not unrelated: it makes the displayed FAIL wrong. So the test codifies this bug.

**Reproduction** (helper from §3.0 prepended):
```python
A = b"order_id,order_date,revenue\n1,2024-01-15,100\n2,2024-01-16,200\n3,2024-01-17,150\n3,2024-01-18,999\n"
B = b"order_id,order_date,revenue\n10,2024-02-15,100\n11,2024-02-16,200\n12,2024-02-17,150\n13,2024-02-18,999\n"
at = page(A); click(at, "Run rules")
print("file A :", banners(at, "duplicate"))
at.file_uploader[0].set_value(("b.csv", B, "text/csv")); at.run(timeout=30)   # next month, unique keys
print("file B :", banners(at, "Loaded **"), banners(at, "duplicate"))
at.file_uploader(key="baseline_upload").set_value(("base1.csv", A.split(b"3,2024")[0], "text/csv")); at.run(timeout=30)
click(at, "Compare to baseline"); print("compare:", banners(at, "Row count went"))
at.file_uploader(key="baseline_upload").set_value(("base2.csv", B, "text/csv")); at.run(timeout=30)
at.number_input(key="drift_volume_threshold").set_value(500.0); at.run(timeout=30)
print("swap+500%:", banners(at, "Row count went"))
```
```
file A : ["**FAIL** — Column 'order_id' has 2 row(s) with duplicate value(s). (2 offending row(s); observed: 2, expected: 0)"]
file B : ['Loaded **b.csv** — 4 rows × 3 columns.'] ["**FAIL** — Column 'order_id' has 2 row(s) with duplicate value(s). (2 offending row(s); observed: 2, expected: 0)"]
compare: ['**WARNING** — Row count went from 2 to 4 (+100.0%), beyond the ±10.0% threshold. ...']
swap+500%: ['**WARNING** — Row count went from 2 to 4 (+100.0%), beyond the ±10.0% threshold. ...']
```

**Fix:**
- Store each run as `(fingerprint, results)`, where the fingerprint is a hash of the file bytes (current and baseline), `project.to_json()`, `rules_to_json(active_rules)` and the drift thresholds.
- On every rerun, render the results only if the fingerprint matches; otherwise drop them or show "Results are out of date: re-run".
- Rewrite the test above to assert that a severity change marks results stale.
- This must land before an exporter reads `session_state`.

---

### H-1 (High): Non-numeric metric columns: silent PASS in rules, crash in drift

**Where:**
- `app/core/rules/engine.py:221-226` (TRY_CAST; failed casts silently ignored) and `app/core/profiler.py:191`.
- `app/core/drift/distribution_drift.py:110-111` (hard `to_numpy(dtype=float)`).
- `app/core/drift/pipeline.py:317` (catches only `DistributionDriftError`) and `app/ui/compare.py:81` (catches only `NullDriftError`, `VolumeDriftError`).

**What is wrong:** Each module handles a text-valued "metric" differently.
- The rules engine and profiler `TRY_CAST` to `DOUBLE`, so every value becomes NULL and the check "passes" over zero rows.
- Distribution drift raises a raw `ValueError`, which escapes the pipeline and the UI. The page shows a traceback.

Currency symbols and thousands separators are normal in CSV exports. The project's own seeded problem month contains exactly this (`unit_price` becomes `"$12.50"`).

**Failing scenarios:**
- `sales` = `"$-1,200.50"`, `"-$5"` with rule `min_value >= 0`. Actual: **PASS**, "no value(s) below the minimum", observed `None`. Expected: FAIL, or a WARNING that the column has 2 non-numeric values.
- `tests/data` baseline vs problem with `unit_price` configured as a metric (an obvious choice for a price column). Actual: `ValueError: could not convert string to float: '$72.99'`, so no drift report at all. Expected: a schema finding (already produced: float→string) plus "could not test distribution of `unit_price`: 929/929 values non-numeric".

**Reproduction:**
```python
import io, duckdb
from pathlib import Path
from app.core.ingestion import load_csv
from app.core.config import DatasetProject
from app.core.rules.engine import evaluate_rules
from app.core.rules.schema import RuleDefinition
from app.core.drift.pipeline import run_drift_checks
df, _ = load_csv(io.StringIO('id,sales\n1,"$-1,200.50"\n2,"-$5"\n'))
r = evaluate_rules(df, duckdb.connect(), [RuleDefinition(rule_id="r", column_name="sales", rule_type="min_value", parameters={"min_value": 0})])[0]
print(r.status.value, "|", r.explanation, "| observed:", r.observed_value)
D = Path("tests/data")
b, p = load_csv(D / "sales_baseline.csv")[0], load_csv(D / "sales_problem.csv")[0]
proj = DatasetProject(name="s", primary_key="order_id", date_column="order_date",
                      dimension_columns=("store", "region", "category"), metric_columns=("revenue", "unit_price"))
try: run_drift_checks(b, p, proj)
except Exception as e: print(type(e).__name__, e)
```
```
pass | Column 'sales' has no value(s) below the minimum (0). | observed: None
ValueError could not convert string to float: '$72.99'
```

**Fix:**
- Have `min_value` also return `COUNT(*) FILTER (WHERE col IS NOT NULL AND TRY_CAST(col AS DOUBLE) IS NULL)`. When it is greater than 0, return WARNING/FAIL ("N non-numeric values could not be checked"). If *no* value is numeric, never return PASS.
- In distribution drift, coerce with `pd.to_numeric(errors="coerce")`, report the unparseable count, and raise `DistributionDriftError` when too few numeric values remain, so the existing per-metric finding path handles it.
- Same for `SUM()` in segment contribution (it raises `BinderException` on `VARCHAR`).
- Consider warning at config time when a metric's inferred type is not `integer`/`float`.

---

### H-2 (High): Cardinality drift compares `str()` of pandas dtypes, so one blank in an integer dimension flips every value

**Where:** `app/core/drift/cardinality_drift.py:108-109` (`frozenset(str(row[0]) ...)`).

**What is wrong:** pandas reads an integer column with any blank as `float64`. DuckDB then returns `1.0`, not `1`, and `str()` turns it into `"1.0"`. The baseline set `{"1","2","3"}` and the current set `{"1.0","2.0","3.0"}` are disjoint.

Store, region and product IDs are very often integers, and a single missing value in next month's file is ordinary. Schema drift correctly reports no change (both sides infer `integer`), so this is a pure false positive. It would also be sent to a stakeholder as "Store IDs 1, 2, 3 disappeared".

**Failing scenario:** `store` = 1,2,3,1,2,3 in baseline; the same with one blank in current. Actual: WARNING "new: 1.0, 2.0, 3.0; disappeared: 1, 2, 3". Expected: PASS (the null is null drift's business).

**Reproduction:**
```python
import io
from app.core.ingestion import load_csv
from app.core.config import DatasetProject
from app.core.drift.pipeline import run_drift_checks
base = "id,day,store\n" + "".join(f"{i},2024-01-01,{i % 3 + 1}\n" for i in range(6))
cur = base.replace("5,2024-01-01,3", "5,2024-01-01,")          # one store_id left blank
proj = DatasetProject(name="t", primary_key="id", date_column="day", dimension_columns=("store",))
for f in run_drift_checks(load_csv(io.StringIO(base))[0], load_csv(io.StringIO(cur))[0], proj):
    if f.drift_type.value in ("schema", "cardinality"): print(f.status.value, "|", f.explanation)
```
```
pass | Schema unchanged (3 columns).
warning | Values of 'store' changed — new: 1.0, 2.0, 3.0; disappeared: 1, 2, 3.
```

**Fix:**
- Normalize values to a canonical string before comparing, e.g. integral floats to `int`, or `CAST(col AS VARCHAR)` after casting integral `DOUBLE` to `BIGINT`.
- Better: read dimension (and key) columns as text at ingestion (`dtype=str` for configured dimensions), so "store 14" means the same thing in both files.
- Add a test with an integer dimension and a null.

---

### H-3 (High): Segment contribution share explodes when the net change is (near) zero

**Where:**
- `app/core/drift/segment_contribution.py:127-133` (totals summed separately) and `:146` (`change / total_change if total_change != 0`).
- `app/core/drift/pipeline.py:370` (the same exact-zero test) and `:375-399` (wording).

**What is wrong:** `total_change` is the difference of two independently computed float `SUM`s. When the true net change is 0 (a redistribution between segments, which is exactly what distribution drift detects), the difference is rounding noise of about 1e-11. It passes the `!= 0` guard and becomes the denominator.

Even without float noise, a small net change next to large offsetting moves gives shares in the thousands of percent. "X% of the change" is not a meaningful statement there.

**Failing scenario:** Store A sales halve and store B gains exactly the same amount, so the net change is 0.00. Actual finding text: "store=A moved against the overall increase in sales (-24,932.73), offsetting **34267283183999388%** of it". It sits next to `expected_value` "total change +0.00", which contradicts the "increase". Expected: "Revenue was redistributed: A -24,932.73, B +24,932.73, net ≈ 0".

**Reproduction:**
```python
import io, numpy as np, pandas as pd
from app.core.ingestion import load_csv
from app.core.config import DatasetProject
from app.core.drift.pipeline import run_drift_checks
rng = np.random.default_rng(0); a = rng.normal(100, 10, 500); b = rng.normal(100, 10, 500)
base = pd.DataFrame({"id": range(1000), "day": "2024-01-01", "store": ["A"]*500 + ["B"]*500, "sales": np.r_[a, b].round(2)})
cur = base.copy(); cur.loc[:499, "sales"] = (a*0.5).round(2); cur.loc[500:, "sales"] = (b + a*0.5).round(2)
cur.loc[999, "sales"] -= round(cur.sales.sum() - base.sales.sum(), 2)    # net change is exactly 0.00
csv = lambda d: load_csv(io.StringIO(d.to_csv(index=False)))[0]
proj = DatasetProject(name="t", primary_key="id", date_column="day", dimension_columns=("store",), metric_columns=("sales",))
for f in run_drift_checks(csv(base), csv(cur), proj):
    if f.drift_type.value == "segment_contribution": print(f.explanation, "|", f.expected_value)
```
```
store=A moved against the overall increase in sales (-24,932.73), offsetting 34267283183999388% of it. | total change +0.00
```

**Fix:**
- Compute `total_change` as the sum of segment changes, so the identity holds by construction.
- Compute gross movement as `Σ|change|`.
- If `|total_change| < ε · gross` (say ε = 1%), report a redistribution finding (top movers by absolute change, shares of *gross* movement) instead of a share of net change.
- Cap or suppress share percentages beyond, say, ±200%.
- Add tests for net-zero and near-zero totals with non-integer data. Today every segment test uses integers.

---

### H-4 (High): Drift suite crashes when a dimension column changes type

**Where:** `app/core/drift/segment_contribution.py:185-186` (`IS NOT DISTINCT FROM` / `COALESCE(b.d, c.d)` across sides). The error propagates through `pipeline.py:136-138` and is uncaught at `compare.py:81`.

**What is wrong:** If a dimension is integer in one file and text in the other (a stray `"unknown"`, `"N/A"` or `"014"`), DuckDB refuses to `COALESCE` `BIGINT` with `VARCHAR`. The whole suite aborts with a traceback.

ARCHITECTURE §5.3 promises that a missing column "becomes a finding, not an exception". A type change in a dimension is the same kind of event, and schema drift would have reported it as a FAIL if the suite had been allowed to finish. The validation run never hit this because every seeded dimension was already text (see §3.x, item 1).

**Failing scenario:** `store` = 1/2 in baseline; current has one `"unknown"` and sales tripled (so segment contribution runs). Actual: `BinderException: Cannot mix values of type BIGINT and VARCHAR in COALESCE`. Expected: schema FAIL `store integer → string`, plus the other findings.

**Reproduction:**
```python
import io, numpy as np, pandas as pd
from app.core.ingestion import load_csv
from app.core.config import DatasetProject
from app.core.drift.pipeline import run_drift_checks
base = pd.DataFrame({"id": range(40), "day": "2024-01-01", "store": [1, 2]*20, "sales": np.arange(40.0)})
cur = base.assign(sales=base.sales*3, store=base.store.astype(object)); cur.loc[0, "store"] = "unknown"
csv = lambda d: load_csv(io.StringIO(d.to_csv(index=False)))[0]
proj = DatasetProject(name="t", primary_key="id", date_column="day", dimension_columns=("store",), metric_columns=("sales",))
try: run_drift_checks(csv(base), csv(cur), proj)
except Exception as e: print(type(e).__name__, str(e).splitlines()[0])
```
```
BinderException Binder Error: Cannot mix values of type BIGINT and VARCHAR in COALESCE operator - an explicit cast is required
```

**Fix:**
- Cast every dimension to `VARCHAR` in the segment SQL (`CAST(d AS VARCHAR)` in both CTEs). This also fixes the H-2 float labels if integral doubles are normalized first.
- More generally, wrap each check in the pipeline so one failing check becomes a WARNING finding ("could not run segment contribution: …") instead of aborting the suite (see §5 item 5).

---

### H-5 (High): An imported rule for a missing column is silently re-pointed at the first column

**Where:** `app/ui/upload.py:221-222` (seeds `rule_<type>_column` with the imported name) and `:476-481` (a `selectbox` whose session value is not in `options`; Streamlit silently falls back to `options[0]`).

**What is wrong:** The engine deliberately reports a missing column as a violation (`engine.py:92`, ADR-0002 "a stale config against a new file"). The UI makes that path unreachable.
- An imported rule whose column is absent is shown, enabled and evaluated against the file's *first* column.
- No warning is shown.
- The success banner says the rules were loaded.

**Failing scenario:** Import `not_null` on `customer_id` into a file without that column. Actual: the column widget shows `order_id`, and the result is "PASS: Column 'order_id' has no null value(s)". Expected: "FAIL: Column 'customer_id' is not present", or an import warning that names the column.

**Reproduction** (helper prepended):
```python
import json
at = page(b"order_id,order_date,region\n1,2024-01-15,\n2,2024-01-16,East\n")
cfg = json.dumps([{"rule_id": "n", "column_name": "customer_id", "rule_type": "not_null"}]).encode()
at.file_uploader(key="rules_config_upload").set_value(("rules.json", cfg, "application/json")); at.run(timeout=30)
print("column widget:", at.selectbox(key="rule_not_null_column").value, "| warnings:", banners(at, "customer_id"))
click(at, "Run rules"); print(banners(at, "null value"))
```
```
column widget: order_id | warnings: []
["**PASS** — Column 'order_id' has no null value(s). (0 offending row(s); observed: 0, expected: 0)"]
```

**Fix:**
- On import, check every `column_name` against `column_names`. List mismatches in an `st.warning`, and either leave those rules disabled or keep them in the active set *as imported*, so the engine's missing-column path reports them.
- Never write a value into a selectbox's session key that is not in its options.

---

### H-6 (High): Columns differing only by case resolve to the same DuckDB column

**Where:**
- `app/core/sql_utils.py:14-16`: `quote_ident` quotes, but DuckDB still binds quoted identifiers case-insensitively.
- `app/core/rules/engine.py:92`: Python's case-sensitive membership test passes.
- `app/core/ingestion.py:90`: no check for case collisions.

**What is wrong:** With columns `Sales` and `sales`, every query on `"sales"` reads `Sales`. Profiling, rules, cardinality and segment contribution all report the other column's numbers, with no error.

Likelihood is lower than H-1/H-2: exports with both `ID` and `id`, or `Total` and `total`, do occur, but they are not the norm. The impact is total, silent and hard to diagnose, and the guard is one line.

**Failing scenario:** `Sales` = 100/200/300, `sales` = all blank. Actual: profile says `sales` has 0 nulls, mean 200; rule `not_null(sales)` gives PASS. Expected: 3 nulls, mean `None`, FAIL; or ingestion rejects the file.

**Reproduction:**
```python
import io, duckdb
from app.core.ingestion import load_csv
from app.core.config import create_dataset_project
from app.core.profiler import profile_dataset
from app.core.rules.engine import evaluate_rules
from app.core.rules.schema import RuleDefinition
df, _ = load_csv(io.StringIO("id,day,Sales,sales\n1,2024-01-01,100,\n2,2024-01-02,200,\n3,2024-01-03,300,\n"))
p = create_dataset_project(name="t", primary_key="id", date_column="day", metric_columns=["sales"], available_columns=list(df.columns))
rep = profile_dataset(df, p)
print([(c.name, c.null_count) for c in rep.columns if c.name.lower() == "sales"], rep.metric_summaries[0])
print(evaluate_rules(df, duckdb.connect(), [RuleDefinition(rule_id="r", column_name="sales", rule_type="not_null")])[0].explanation)
```
```
[('Sales', 0), ('sales', 0)] MetricSummary(name='sales', mean=200.0, std=100.0, min=100.0, max=300.0)
Column 'sales' has no null value(s).
```

**Fix:** In `load_csv`, raise `IngestionError` when `len({c.casefold() for c in cols}) < len(cols)`, naming the colliding headers. This is the same check needed for M-11. Alternatively, open DuckDB connections with `SET preserve_identifier_case = true` *and* verify that the binding is case-sensitive; rejecting the file is simpler and safer.

---

### M-1 (Medium): Null-rate drift "exactly at threshold" depends on float rounding

**Where:** `app/core/drift/null_drift.py:96` (`abs(current_rate - baseline_rate) > threshold`).

**What is wrong:** The stated convention is "exactly at threshold is not flagged". The difference of two float rates is not exact: `0.4 - 0.3 = 0.10000000000000003`, but `0.3 - 0.2 = 0.09999999999999998`. Whether a 10-point move is flagged depends on where on the 0–1 scale it happens. Round counts (100, 1,000, 2,000 rows) make exact boundary values common.

The boundary test (`tests/test_null_drift.py:89`) uses 0.10→0.20, one of the pairs that happens to round "right", so it passes for the wrong reason. Volume drift is *not* affected: a single division is correctly rounded, and I checked +7/14/28/29/57% at matching thresholds, which all PASS.

**Failing scenario:** 100 rows; nulls 30 → 40 with a 10-point threshold. Actual: flagged. Expected: not flagged (20 → 30 is not flagged).

**Reproduction:**
```python
import io, pandas as pd
from app.core.ingestion import load_csv
from app.core.config import DatasetProject
from app.core.drift.pipeline import run_drift_checks
csv = lambda d: load_csv(io.StringIO(d.to_csv(index=False)))[0]
p = DatasetProject(name="t", primary_key="id", date_column="day")
for b, c in [(10, 20), (20, 30), (30, 40), (60, 70), (70, 80)]:
    mk = lambda n: csv(pd.DataFrame({"id": range(100), "day": "2024-01-01", "x": [None]*n + [1]*(100-n)}))
    flagged = any(f.drift_type.value == "null_rate" and f.status.value != "pass" for f in run_drift_checks(mk(b), mk(c), p))
    print(f"{b}% -> {c}% nulls (exactly +10 pts, threshold 10 pts): flagged={flagged}")
```
```
10% -> 20% nulls (exactly +10 pts, threshold 10 pts): flagged=False
20% -> 30% nulls (exactly +10 pts, threshold 10 pts): flagged=False
30% -> 40% nulls (exactly +10 pts, threshold 10 pts): flagged=True
60% -> 70% nulls (exactly +10 pts, threshold 10 pts): flagged=False
70% -> 80% nulls (exactly +10 pts, threshold 10 pts): flagged=True
```

**Fix:**
- Compare with an epsilon: `delta - threshold > 1e-9`.
- Or compare exactly with `fractions.Fraction(null_count, row_count)` and a threshold parsed from the UI's integer basis points (the UI already takes percentage points).
- Parameterize the boundary test over several base rates.

---

### M-2 (Medium): `max_date_age` gives wrong verdicts on non-ISO dates and future dates

**Where:**
- `app/core/rules/engine.py:266-267` and `app/core/profiler.py:259-262`: DuckDB `TRY_CAST(… AS DATE)` accepts ISO only.
- `app/core/ingestion.py:172`: pandas `format="mixed"` accepts US/EU formats.
- `engine.py:295`: no lower bound on age.

**What is wrong:**
1. Type inference says `date` for `10/28/2026`, but the SQL can't parse it. A column of today's US-format dates FAILs freshness with "no valid dates", while `expected_data_type = date` PASSes on the same column. If a column mixes ISO and US formats, the latest *ISO* date wins, so the freshness verdict is arbitrary.
2. `age_days` can be negative. One typo'd future date (`2099-12-31`) makes a table that has been stale for years PASS, "−26727 day(s) old".

**Failing scenarios:** shown in the output below.

**Reproduction:**
```python
import io, duckdb, datetime
from app.core.ingestion import load_csv
from app.core.rules.engine import evaluate_rules
from app.core.rules.schema import RuleDefinition
age = lambda: RuleDefinition(rule_id="a", column_name="day", rule_type="max_date_age", parameters={"max_age_days": 30})
for csv in (f"id,day\n1,{datetime.date.today():%m/%d/%Y}\n",            # today, US format
            "id,day\n1,2020-01-01\n2,2020-02-01\n3,2099-12-31\n"):     # stale data + one typo'd future row
    df, schema = load_csv(io.StringIO(csv))
    r = evaluate_rules(df, duckdb.connect(), [age()])[0]
    print(f"inferred={schema[1].inferred_type} -> {r.status.value}: {r.explanation}")
```
```
inferred=date -> fail: Column 'day' has no valid dates to check.
inferred=date -> pass: Column 'day': latest date is 2099-12-31 (-26727 day(s) old, within the 30-day limit).
```

**Fix:**
- Parse the configured date column once, in pandas, with the same parser that inference uses (or an explicit format chosen in config). Hand DuckDB a real `DATE` column; report the unparseable count everywhere.
- Treat dates after `CURRENT_DATE` (+1 day of tolerance) as a separate violation ("N rows dated in the future"), and compute freshness over non-future dates.

---

### M-3 (Medium): Segment ordering and the reported top segment are nondeterministic on ties

**Where:** `app/core/drift/segment_contribution.py:158` (sort key `abs(contribution_pct)` only; input order is DuckDB's hash-aggregate/join output order).

**What is wrong:**
- ARCHITECTURE §5.3 says "Output is deterministic … segments sorted". Ties in `|share|` are common: equal-and-opposite moves, all-zero shares when the net change is 0, and integer data.
- Ties are broken by row order, which varies with input order and DuckDB parallelism. The same data gives a different "top contributor" sentence, including a segment that moved *against* the change.

**Failing scenario:** A +100, B −100, C +100 (shares +100%, −100%, +100%). Over 30 row-order permutations of the same data, the top segment was A 14×, B 9×, C 7×. The counts themselves vary between runs: an earlier run gave B 15, A 10, C 5.

**Reproduction:**
```python
import numpy as np, pandas as pd
from collections import Counter
from app.core.drift.segment_contribution import analyze_segment_contribution
n = 300_000
base = pd.DataFrame({"store": np.array(list("ABC"))[np.arange(n) % 3], "sales": np.ones(n, dtype=np.int64)})
cur = base.copy()
for s, d in (("A", 1), ("B", -1), ("C", 1)): cur.loc[cur.index[cur.store == s][:100], "sales"] += d
tops = Counter(analyze_segment_contribution(base.sample(frac=1, random_state=i), cur.sample(frac=1, random_state=99 + i),
                                            "sales", ["store"]).top_segment.segment[0][1] for i in range(30))
print("shares: A +100%, B -100%, C +100%; top_segment over 30 row orders of the same data:", dict(tops))
```
```
shares: A +100%, B -100%, C +100%; top_segment over 30 row orders of the same data: {'A': 14, 'B': 9, 'C': 7}
```

**Fix:**
- Sort by `(-abs(change), sign preference for the direction of the total, segment label as text)`, or add `ORDER BY` on the dimension columns in the SQL before the stable Python sort.
- When the top two are tied, say so ("A and C each explain 100%…").

---

### M-4 (Medium): After a rule-config import, every rule widget is locked to the imported values

**Where:**
- `app/ui/upload.py:430-433`: `_seed_rule_widget_state_from_import` runs on every rerun while the file stays in the uploader.
- `:217`: every type absent from the import is force-disabled.
- `:110-111, 121, 131, 154, 169`: per-type parameter functions overwrite their keys whenever `defaults` holds the key.

**What is wrong:** Streamlit reruns the script on every interaction, and the uploader keeps its file. So each rerun writes the imported values back over the user's edits *before* the widgets are created. The user types 500, and the rule runs with the imported 0. The user ticks "Uniqueness", and it unticks itself. The only way out is to remove the JSON from the uploader, which nothing on the page explains.

**Failing scenario:** see the output below.

**Reproduction** (helper prepended):
```python
import json
at = page(b"order_id,order_date,revenue\n1,2024-01-15,100\n2,2024-01-16,200\n")
cfg = json.dumps([{"rule_id": "m", "column_name": "revenue", "rule_type": "min_value", "parameters": {"min_value": 0}}]).encode()
at.file_uploader(key="rules_config_upload").set_value(("rules.json", cfg, "application/json")); at.run(timeout=30)
at.number_input(key="rule_min_value_min_value").set_value(500.0); at.run(timeout=30)
print("typed 500 -> widget:", at.number_input(key="rule_min_value_min_value").value)
at.checkbox(key="rule_uniqueness_enabled").check(); at.run(timeout=30)
print("ticked uniqueness -> enabled:", at.checkbox(key="rule_uniqueness_enabled").value)
click(at, "Run rules"); print(banners(at, "minimum"))
```
```
typed 500 -> widget: 0.0
ticked uniqueness -> enabled: False
["**PASS** — Column 'revenue' has no value(s) below the minimum (0.0). (0 offending row(s); observed: 100.0, expected: >= 0.0)"]
```

**Fix:**
- Seed once per distinct upload: keep `st.session_state["rules_import_id"] = (file_id or name, hash(bytes))` and seed only when it changes.
- Or apply imports through an explicit "Apply imported rules" button, which also makes "import replaces your current rules" a visible action.

---

### M-5 (Medium): The UI can hold only one rule per rule type; extra imported rules are silently dropped

**Where:** `app/ui/upload.py:212` and `:441-443` (`{r.rule_type: r for r in imported_rules}`, so the last one wins), and `:449-512` (one widget set per `RuleType`).

**What is wrong:**
- SOW §2.4 asks for "Not-null on key/dimension columns" (plural), and the engine supports any number of rules.
- The page can express one `not_null`, one `min_value`, and so on.
- Importing two rules of one type reports "Loaded 2 rule(s)" and runs one, and the next export loses the other.

**Failing scenario:** Import `not_null(order_id)` and `not_null(region)`. Actual: only `region` runs. The null `order_id` key goes unreported.

**Reproduction** (helper prepended):
```python
import json
at = page(b"order_id,order_date,region\n1,2024-01-15,\n,2024-01-16,East\n")
cfg = json.dumps([{"rule_id": "pk", "column_name": "order_id", "rule_type": "not_null"},
                  {"rule_id": "rg", "column_name": "region", "rule_type": "not_null"}]).encode()
at.file_uploader(key="rules_config_upload").set_value(("rules.json", cfg, "application/json")); at.run(timeout=30)
click(at, "Run rules"); print(banners(at, "rule(s) from"), banners(at, "null value"))
```
```
['Loaded 2 rule(s) from the imported configuration.'] ["**FAIL** — Column 'region' has 1 row(s) with null value(s). (1 offending row(s); observed: 1, expected: 0)"]
```

**Fix:**
- Model the UI as a list of rule rows keyed by `rule_id` (for example `st.data_editor` or "add rule" rows), not one expander per type. A `multiselect` of columns per rule type is a cheaper interim fix.
- At minimum, warn when an import contains several rules of one type.

---

### M-6 (Medium): JSON imports trust their input

**Where:**
- `app/core/rules/schema.py:74-79`: `_require_number` accepts `nan`/`inf`, and `json.loads` accepts `NaN`/`Infinity`.
- `app/core/rules/engine.py:224`: `min_value` is interpolated into SQL as `{min_value}`.
- `app/core/config.py:69-84`: no type checks in `from_dict`.
- `app/ui/upload.py:121, 131, 154, 169`: lossy `int()`/`round()` seeding.
- `:271`: catches only `ConfigError`/`UnicodeDecodeError`.

**What is wrong:** An uploaded config can:
- (a) crash the run: `min_value: NaN` becomes SQL `x < nan`, a `BinderException`, uncaught at `upload.py:533`;
- (b) crash the page: `max_age_days: Infinity` raises `OverflowError` in `int()`;
- (c) create a rule that can never fail: `max_age_days: Infinity` leaves a 26-year-old date "within the inf-day limit";
- (d) be mis-parsed: `"dimension_columns": "store"` becomes `('s','t','o','r','e')`;
- (e) crash the page with raw `AttributeError`/`TypeError` for `"name": 5` or `"metric_columns": null`;
- (f) be silently changed on round-trip: `max_null_rate: 0.004` becomes slider 0%, i.e. a 0% limit; `0.055` becomes 6%; fractional `min_rows` are truncated.

There is no code execution or SQL-injection path here: only numbers are interpolated, and identifiers are quoted (§4).

**Reproduction (core):**
```python
import io, duckdb
from app.core.config import DatasetProject
from app.core.ingestion import load_csv
from app.core.rules.engine import evaluate_rules
from app.core.rules.schema import rules_from_json
rules = rules_from_json('[{"rule_id":"m","column_name":"v","rule_type":"min_value","parameters":{"min_value":NaN}},'
                        ' {"rule_id":"a","column_name":"d","rule_type":"max_date_age","parameters":{"max_age_days":Infinity}}]')
df, _ = load_csv(io.StringIO("v,d\n5,2000-01-01\n"))
print("accepted:", [r.parameters for r in rules])
try: evaluate_rules(df, duckdb.connect(), rules[:1])
except Exception as e: print(type(e).__name__, str(e).splitlines()[0])
print(evaluate_rules(df, duckdb.connect(), rules[1:])[0].explanation)
for text in ('{"name":"p","primary_key":"id","date_column":"day","dimension_columns":"store"}',
             '{"name":5,"primary_key":"id","date_column":"day"}',
             '{"name":"p","primary_key":"id","date_column":"day","metric_columns":null}'):
    try: print("from_json ->", DatasetProject.from_json(text).dimension_columns)
    except Exception as e: print("from_json ->", type(e).__name__, e)
```
```
accepted: [{'min_value': nan}, {'max_age_days': inf}]
BinderException Binder Error: Referenced column "nan" not found in FROM clause!
Column 'd': latest date is 2000-01-01 (9797 day(s) old, within the inf-day limit).
from_json -> ('s', 't', 'o', 'r', 'e')
from_json -> AttributeError 'int' object has no attribute 'strip'
from_json -> TypeError 'NoneType' object is not iterable
```

**Reproduction (UI, M-6b; helper prepended):**
```python
at = page(b"order_id,order_date\n1,2024-01-15\n")
at.file_uploader(key="rules_config_upload").set_value(("r.json",
    b'[{"rule_id":"a","column_name":"order_date","rule_type":"max_date_age","parameters":{"max_age_days":Infinity}}]',
    "application/json")); at.run(timeout=30)
print("page exception:", [e.value for e in at.exception])
at = page(b"order_id,order_date\n1,2024-01-15\n")
at.file_uploader(key="rules_config_upload").set_value(("r.json",
    b'[{"rule_id":"n","column_name":"order_id","rule_type":"null_rate_threshold","parameters":{"max_null_rate":0.004}}]',
    "application/json")); at.run(timeout=30)
print("imported max_null_rate 0.004 -> slider:", at.slider(key="rule_null_rate_threshold_max_null_rate").value, "%")
```
```
page exception: ['cannot convert float infinity to integer']
imported max_null_rate 0.004 -> slider: 0 %
```

**Fix:**
- Require `math.isfinite` in `_require_number`. Bind `min_value` as a parameter (`con.execute(sql, [min_value])`) instead of formatting it.
- Validate `DatasetProject.from_dict` types: strings for scalars, `list[str]` for role lists. Reject anything else with `ConfigError`.
- Make the UI widgets able to represent every value the schema accepts (a float percent with 0.1 steps, or `number_input` on the fraction), or warn when an imported value is rounded.

---

### M-7 (Medium; High once an HTML export exists): CSV content is rendered as Markdown

**Where:**
- `app/ui/findings_view.py:27-29`: the `st.success/warning/error` body is Markdown.
- The explanations embed raw CSV values and column names: `pipeline.py:275-283` (cardinality values), `:190-222` (column names), `:381-390` (segment labels), and rule explanations.
- Also `upload.py:237, 270` (file name and project name inside `**…**`).

**What is wrong:** Any cell value in a dimension column, and any header, becomes live Markdown in a verdict banner:
- an image tag fetches an external URL when the report is viewed (tracking/beacon);
- a link renders as a clickable "Click here to re-verify your account".

Raw HTML is escaped by Streamlit (verified), so this is not script execution. But the planned HTML/PDF exporter will consume the same `explanation` strings. Unless escaping is designed in, that becomes stored XSS in a document sent to clients.

**Failing scenario:** The current file has a `region` value `![x](http://127.0.0.1:8765/beacon.png?leak=1) [Click here to re-verify your account](https://example.com/phish)`. Actual (in Chromium): the cardinality banner contains `<img src="http://127.0.0.1:8765/beacon.png?leak=1">` and `<a href="https://example.com/phish">`, and the local server logged the request. Expected: literal text.

**Reproduction:** run `streamlit run harness.py --server.port 8599 --server.headless true` with this harness in the repo root:
```python
import io
from app.core.ingestion import load_csv
from app.core.config import DatasetProject
from app.core.drift.pipeline import run_drift_checks
from app.ui.findings_view import render_finding
EVIL = "![x](http://127.0.0.1:8765/beacon.png?leak=1) [Click here to re-verify your account](https://example.com/phish)"
b, _ = load_csv(io.StringIO("id,day,region\n1,2024-01-01,West\n2,2024-01-02,East\n"))
c, _ = load_csv(io.StringIO(f'id,day,region\n1,2024-01-01,West\n2,2024-01-02,"{EVIL}"\n'))
p = DatasetProject(name="t", primary_key="id", date_column="day", dimension_columns=("region",))
for f in run_drift_checks(b, c, p):
    if f.drift_type.value == "cardinality": render_finding(f)
```
Then run `python -m http.server 8765` in another directory, and load the page with Playwright, inspecting `[data-testid=stAlert]`:
```
<img> in alert: ['http://127.0.0.1:8765/beacon.png?leak=1']
<a> in alert: [('Click here to re-verify your account', 'https://example.com/phish')]
beacon server log: "GET /beacon.png?leak=1 HTTP/1.1" 404 -
```
The same harness with `<img src=x onerror=document.title=1337><b>bold</b>` rendered as literal text (0 `<img>`, 0 `<b>`, title unchanged).

**Fix:**
- Keep `Finding.explanation` as plain text, and escape at each sink: Markdown-escape `\`*_[]()!<>#|` before `st.*`, or render with `st.text`/`st.code` for data-derived parts, and `html.escape` in the exporter.
- Better: give `Finding` structured fields (column, values) and let renderers format them.
- Cap value lists (see L-3).

---

### M-8 (Medium): Schema drift FAILs on benign type-inference flips

**Where:** `app/core/drift/schema_drift.py:63-71` with severity in `pipeline.py:209-223`. Inference is in `ingestion.py:160-170`: whole-number values give `integer`, an all-empty column gives `string`.

**What is wrong:** The inferred type is a property of this month's *values*, not of the column's contract. Two everyday cases produce FAIL, the same severity as a removed column:
- One value with cents in a whole-dollar column: `integer → float`.
- A column that was empty last month and filled this month: `string → integer`.

The SOW's success criterion is whether the user will "trust its output enough to act on it". Recurring false FAILs work against that.

**Failing scenario / reproduction:**
```python
import io
from app.core.ingestion import load_csv
from app.core.config import DatasetProject
from app.core.drift.pipeline import run_drift_checks
csv = lambda t: load_csv(io.StringIO(t))[0]
base = "id,day,sales,promo\n" + "".join(f"{i},2024-01-01,{100 + i},\n" for i in range(50))
cur = base.replace("7,2024-01-01,107,", "7,2024-01-01,107.50,")                        # one sale with cents
cur2 = "id,day,sales,promo\n" + "".join(f"{i},2024-01-01,{100 + i},{i % 2}\n" for i in range(50))  # promo now filled
p = DatasetProject(name="t", primary_key="id", date_column="day", metric_columns=("sales",))
for c in (cur, cur2):
    print([f"{f.status.value}: {f.explanation}" for f in run_drift_checks(csv(base), csv(c), p) if f.drift_type.value == "schema"])
```
```
["fail: Column 'sales' changed type from integer to float."]
["fail: Column 'promo' changed type from string to integer."]
```

**Fix:**
- Treat `integer → float` as compatible: at most an INFO/PASS note.
- Infer "unknown/empty" for all-null columns instead of `string`, and don't compare unknown types.
- Reserve FAIL for incompatible changes (numeric → string, date → string).

---

### M-9 (Medium): No caching; large files are reprocessed on every interaction

**Where:**
- `app/ui/upload.py:235, 365`: `load_csv` and `profile_dataset` run on every rerun, and there is no `st.cache_*` anywhere in `app/ui`.
- `app/core/ingestion.py:76`: `engine="python"`.
- `ingestion.py:172`: `pd.to_datetime(format="mixed")` tries every value of every text column.
- `profiler.py:175`: inference runs again per profile, i.e. three times per drift run.

**What is wrong:** Every checkbox, selectbox or slider click re-reads, re-infers and re-profiles the file. Measured on a synthetic 10-column, 500k-row, 36 MB file (SOW limit ~50 MB):

| Step | Time |
|---|---|
| `load_csv` | 17.5 s (of which `read_csv` with the python engine 3.4 s vs 0.2 s with the C engine; inference of one free-text "Customer 123456" column 9.2 s) |
| `profile_dataset` | 13.2 s |
| `run_drift_checks` (same file twice) | 26.1 s |
| Peak RSS | 875 MB |

So each widget interaction on that file costs about 31 s before the rule widgets render. At 100k rows / 7 MB it is still about 6 s per click.

**Reproduction:** generate the file and time the steps:
```python
import time, numpy as np, pandas as pd
from app.core.ingestion import load_csv
from app.core.config import create_dataset_project
from app.core.profiler import profile_dataset
n = 500_000; rng = np.random.default_rng(1)
pd.DataFrame({"order_id": np.arange(n), "order_date": pd.Timestamp("2024-01-01") + pd.to_timedelta(rng.integers(0, 365, n), "D"),
    "store": rng.integers(1, 50, n), "category": rng.choice(["Furniture", "Office", "Tech", "Garden"], n),
    "customer_name": [f"Customer {i}" for i in rng.integers(0, 10**6, n)], "notes": rng.choice(["ok", "late", "n/a", ""], n),
    "sales_usd": rng.gamma(2, 50, n).round(2), "units": rng.integers(1, 20, n), "discount": rng.random(n).round(3),
    "channel": rng.choice(["web", "store"], n)}).to_csv("/tmp/big.csv", index=False)
t = time.time(); d, s = load_csv("/tmp/big.csv"); print(f"load_csv {time.time() - t:.1f}s")
p = create_dataset_project(name="t", primary_key="order_id", date_column="order_date", dimension_columns=["store", "category"],
                           metric_columns=["sales_usd", "units"], available_columns=list(d.columns))
t = time.time(); profile_dataset(d, p); print(f"profile_dataset {time.time() - t:.1f}s")
```
```
load_csv 18.8s
profile_dataset 13.2s
```
(This condensed generator writes a 33 MB file; the table above came from the same columns with longer `notes` strings, 36 MB.)

**Fix:**
- Wrap `load_csv` and `profile_dataset` in `st.cache_data`, keyed on the file bytes hash and the project JSON (ADR-0001 already anticipates caching in `ui`).
- Use the C engine.
- Short-circuit date inference: test a sample of about 200 values first, and skip `to_datetime` when the column contains no digits.
- Pass the `ColumnSchema` list into `profile_dataset` instead of re-inferring.
- Measure memory with two 50 MB files before deploying to Community Cloud.

---

### M-10 (Medium): The ADR-0001 boundary test cannot fail

**Where:** `tests/test_smoke.py:11-24`. The claim it backs is in `docs/adr/0001-separate-core-from-ui.md` ("Update (Day 18)": "a stray `import streamlit` in `core` fails the suite").

**What is wrong:**
- The test checks only whether a module's `__dict__` contains the *name* `streamlit`. `import streamlit as st` binds `st`; `from streamlit import x` binds `x`.
- It also only inspects `app.core` submodules that other tests happen to have imported. Run alone, it inspects only the package `__init__`.
- Today's core is clean (`grep` finds no Streamlit import in `app/core`), but nothing enforces it.

**Reproduction** (on a pristine export of the tag, not the working copy):
```bash
S=$(mktemp -d) && git archive v0.3-drift-detection | tar -x -C "$S" && cd "$S"
sed -i 's/^from __future__ import annotations$/&\nimport streamlit as st  # violates ADR-0001/' app/core/drift/pipeline.py
grep -n "import streamlit" app/core/drift/pipeline.py
python -m pytest -q -p no:cacheprovider 2>&1 | tail -1
```
```
28:import streamlit as st  # violates ADR-0001
219 passed in 12.12s
```

**Fix:**
- In a subprocess, run `python -c "import sys, pkgutil, importlib, app.core; [importlib.import_module(m.name) for m in pkgutil.walk_packages(app.core.__path__, 'app.core.')]; assert 'streamlit' not in sys.modules"`.
- Or add a static check: AST-scan `app/core/**/*.py` for `Import`/`ImportFrom` of `streamlit`, or use import-linter.
- Correct the ADR update.

---

### M-11 (Medium): Duplicate or whitespace-variant headers crash or are silently renamed

**Where:** `app/core/ingestion.py:90-95`. Columns are stripped *after* pandas has de-duplicated them, then `df[column]` returns a DataFrame.

**What is wrong:**
- `id,sales, sales` produces two columns named `sales`. `infer_column_type(df["sales"])` then raises `AttributeError`, so the upload page shows a traceback. (The UI catches only `IngestionError`, `upload.py:236`.)
- An exact duplicate header is silently renamed `sales.1`. Rules and configs then point at whichever copy the user guesses. The SOW asks for duplicate column names to be handled, not hidden.

**Reproduction:**
```python
import io
from app.core.ingestion import load_csv
for text in ("id,sales, sales\n1,2,3\n", "id,sales,sales\n1,2,3\n"):
    try: print(repr(text.splitlines()[0]), "->", list(load_csv(io.StringIO(text))[0].columns))
    except Exception as e: print(repr(text.splitlines()[0]), "->", type(e).__name__, e)
```
```
'id,sales, sales' -> AttributeError 'DataFrame' object has no attribute 'str'
'id,sales,sales' -> ['id', 'sales', 'sales.1']
```

**Fix:** Read the header row yourself (or use `pd.read_csv(..., nrows=0)`), strip it, and raise `IngestionError` listing any duplicates after `strip()` and `casefold()` (shared with H-6).

---

### L-1 (Low): Ingestion edge cases

**Where:** `app/core/ingestion.py:73` (sniffer needs a delimiter), `:76` (pandas default `na_values`), `:172` (permissive date parsing).

- A valid single-column CSV is rejected with "Could not detect a consistent delimiter".
- `NA` (Namibia, North America, "Not Applicable" as a real category) becomes null, which inflates null rates and fails `not_null`.
- `1/2`, `3/4` (fractions or sizes), `May`/`June` and `12-01` are typed `date`.

**Reproduction:**
```python
import io, pandas as pd
from app.core.ingestion import load_csv, infer_column_type
try: load_csv(io.StringIO("id\n1\n2\n3\n"))
except Exception as e: print("single column ->", type(e).__name__, str(e)[:60], "...")
print("country codes ->", load_csv(io.StringIO("id,country\n1,NA\n2,FR\n"))[0]["country"].tolist())
print({tuple(v): infer_column_type(pd.Series(v)) for v in (["1/2", "3/4"], ["May", "June"], ["12-01", "12-02"])})
```
```
single column -> IngestionError Could not detect a consistent delimiter. Ensure the file is  ...
country codes -> [nan, 'FR']
{('1/2', '3/4'): 'date', ('May', 'June'): 'date', ('12-01', '12-02'): 'date'}
```

**Fix:**
- Fall back to `,` when the sniffer fails on a file whose first line has no candidate delimiter.
- Use `keep_default_na=False, na_values=[""]`, or make NA tokens configurable.
- Require a year-like component before inferring `date`.

### L-2 (Low): NULL keys counted as duplicates

**Where:** `app/core/rules/engine.py:136-141` and `profiler.py:228-246`. `PARTITION BY` / `GROUP BY` group NULLs together.

Two blank IDs are reported as "2 row(s) with duplicate value(s)". This conflates `not_null` with `uniqueness` and double-reports one problem. Reproduction: `id,v\n1,a\n,b\n,c\n` with `uniqueness(id)` prints `Column 'id' has 2 row(s) with duplicate value(s).`

**Fix:** Add `WHERE col IS NOT NULL` in both queries, and document it.

### L-3 (Low): No guard on dimension cardinality

**Where:** `app/core/drift/cardinality_drift.py:98-109` and `pipeline.py:272-288`.

Configuring an ID-like column as a dimension (easy to do: dimensions and metrics are free multiselects) materializes every distinct value and lists them all in one banner. On the project's own *clean* control month with `customer_email` as the dimension, the result is a WARNING whose explanation is 40,976 characters ("+902 new, -977 gone"). On a 50 MB file this is megabytes of Markdown per rerun. Reproduction: `run_drift_checks(baseline, control, DatasetProject(..., dimension_columns=("customer_email",)))`.

**Fix:**
- Warn at config time when `distinct_count / row_count` exceeds about 0.5, or when distinct values exceed about 1,000.
- In findings, report counts plus the first N values.

### L-4 (Low): Overlapping roles and non-unique `finding_id`s

**Where:** `app/core/config.py:135-160` and `pipeline.py:175`.

- `create_dataset_project` accepts the same column as primary key, date, dimension and metric, and duplicates within `metric_columns`. That yields duplicate findings and duplicate segment rows.
- The PASS id `distribution:ok` collides with a metric named `ok`. A future exporter keyed on `finding_id` (as the tests' `_by_id` already is) would silently drop findings.

**Fix:** Validate roles: no duplicates, and a dimension may not also be a metric. Use a distinct namespace for pass IDs, e.g. `distribution::pass`.

### L-5 (Low): Dependency floor is wrong and unpinned

**Where:** `pyproject.toml:24` (`streamlit>=1.35`) and the absence of a lock file.

- The UI tests require ≥1.60 (`AppTest.download_button`); at 1.56–1.59 two fail, and at ≤1.54 eight fail (see §1).
- `scikit-learn` is a dependency but is imported nowhere.
- `pip install -e .[dev]` today gives a green suite only because the latest Streamlit happens to satisfy it.

**Fix:** Set `streamlit>=1.60`, add a lock or constraints file, and drop unused dependencies.

### L-6 (Low): Documentation and test-oracle drift

- **Broken links:** `README.md:84`, `docs/ARCHITECTURE.md:50` and `:429` link to `adr/0001-core-ui-separation.md`. The file is `0001-separate-core-from-ui.md`.
- **ARCHITECTURE claims contradicted by the code:**
  - §5.3 "Output is deterministic": see M-3.
  - §5.4 "per-segment changes sum to *exactly* the total change": they are computed separately and differ by float noise, which is the root of H-3.
  - §5.6 "cleared whenever the file … changes": see C-1.
  - §5.3 "a missing primary key or metric becomes a finding, not an exception": true for missing columns, false for changed types (H-1, H-4).
- **Regression-test oracle:** `tests/test_validation_regression.py:163-177` calls its pandas recomputation "independent". But `groupby` drops NULL keys (`dropna=True`) while the DuckDB code keeps a NULL segment. It agrees only because the seeded data has no null dimensions. Reproduction: with baseline `store=[A,None,None]`, `revenue=[100,50,50]` and current revenue `[100,0,0]`, the core's top segment is `(('store', None),)` while the oracle's groupby keys are `['A']`. Use `groupby(..., dropna=False)`.
- **Missing coverage** (none of these would fail today): non-numeric metric, integer dimension with null, dimension type change, near-zero net change, tie ordering, case-colliding columns, non-ISO or future dates, stale results after a file swap. Every bug in §3 got past the tests for this reason, not because a test was wrong.

---

### 3.x Where I disagree with `docs/validation-log.md`

1. **"6 of 7 detected, 0 false positives" holds for one configuration only.** The project config used (`metrics: revenue, units`) omits `unit_price`, the column the log itself seeds as `"$12.50"` text. Add it as a metric and the suite crashes on the problem month (H-1 reproduction). The seeded data also avoids every input shape behind H-2, H-4, H-6 and M-2: all dimensions are text, all dates ISO, no case collisions, no integer IDs with blanks. The log measured the statistics well but tested a narrow slice of input *shapes*.
2. **F2 ("the pipeline tolerates schema change") is overstated.** It tolerates *missing* columns. It does not tolerate a metric becoming text (H-1) or a dimension changing type (H-4). Both are schema changes, and the second is arguably the most common one.
3. **D1 (effect size 0.07): agree.** I re-ran the false-positive rate at suite level on the log's own simulator, with 3 metrics (`revenue, units, unit_price`), 3 dimensions and 200 clean pairs. At n = 300 per side, 4.5% of pairs produced any finding; at n = 1,500, 0.0%. That matches the log's single-metric numbers, so I found no evidence of a multiple-comparisons problem here (the metrics are correlated). D2–D4: agree, with the M-1 boundary caveat for D2.
4. **F4 / known limitation: I'd raise the severity.** The log calls it a design limit and the README lists it as known. That is fair as a *detection* gap. But SOW §2.5's headline output ("71% of the decline came from Store 14") is exactly this scenario, and the log's own note shows the feature's one real-data answer was confounded: Store 14 was named "only because the volume drop triggered it, and that segment is also simply the largest by revenue". Today, segment contribution under volume drift largely reports "the biggest segment". That claim should not appear in a client-facing export until it is normalized, for example as a mix-vs-rate decomposition or a change relative to each segment's expected share. I'd rate it **High for the reporting milestone**, not a footnote.
5. **"No persistence of configs/baselines": agree.** Out of scope per SOW §3; severity is right. But C-1 shows that the session-scoped state the app *does* keep is not trustworthy either, which matters more than persistence.

## 4. Areas reviewed with no findings

- **SQL injection through identifiers.** Every identifier goes through `quote_ident`. I ran profile, rules, cardinality and segment contribution with a column named `x") FROM dataset; DROP TABLE dataset; --` and one named `we"ird`. All returned correct results (null count 1, mean 2.0, etc.). No string *values* are interpolated into SQL anywhere; the only interpolated value is the numeric `min_value` (M-6).
- **Raw HTML in data.** Escaped by Streamlit; verified in Chromium (M-7 covers Markdown).
- **core → ui boundary.** No module under `app/core` imports Streamlit (grep). The drift and rules code is pure and was fully testable without a runtime. Only the *enforcement* is broken (M-10).
- **Volume drift.** Arithmetic, sign, the empty-baseline `inf` case, negative-threshold validation and the boundary at +7/14/28/29/57% with matching thresholds (all PASS) are correct.
- **Distribution drift.** Both gates are strict (`p < alpha`, `D > threshold`), inputs are validated, NaNs dropped, and too-few-values becomes a per-metric WARNING rather than an abort. Suite-level false-positive rate is in line with the log (§3.x item 3).
- **Segment contribution on clean integer data.** I hand-checked the 71/29% example, the opposite-direction case (150% / −50%) and new and disappeared segments. `FULL OUTER JOIN … IS NOT DISTINCT FROM` correctly keeps new, vanished and NULL segments.
- **Rule boundary conventions.** `null_rate_threshold` (`<=`), `max_date_age` (`<=`) and `row_count_range` (inclusive) are consistent with "at threshold is not flagged"; null-rate equality is exact because it is a single division. Severity → status mapping matches ARCHITECTURE §4.3.
- **Empty and header-only files.** Both are rejected with `IngestionError` before any check runs, so there are no empty-frame division paths downstream (`row_count` guards exist anyway).
- **`_profile_tolerantly`.** The fallback to the first column for a missing PK or date column does not crash, even when that column is an integer (`TRY_CAST(BIGINT AS DATE)` yields NULL).
- **Schema-drift ordering and add/remove detection.** Sorted and deterministic.
- **Test provenance.** `test_drift_pipeline.py`, `test_segment_contribution.py` and `test_null_drift.py` use hand-computed expected values, not values pasted from program output. I found no expected numbers that look copied.

## 5. The five changes I would make first

1. **Bind every displayed result to its inputs (C-1).** Store results with a fingerprint of the file bytes, the baseline bytes, the project, the rules and the thresholds. Render only on a match, otherwise show "out of date". Fix the test that asserts the opposite. The exporter will read this state, so it comes first.
2. **Normalize and validate the frame once, at ingestion and config time (H-1, H-2, H-6, M-11, M-2).**
   - Reject duplicate, whitespace-variant and case-colliding headers.
   - Read configured dimensions and keys as text.
   - Coerce metrics with `to_numeric(errors="coerce")` and carry an unparseable count that rules and drift report instead of ignoring.
   - Parse the date column once with one parser.
   - Every downstream module then sees one consistent, typed frame instead of re-deciding types with a different engine.
3. **Make segment contribution safe to quote to a client (H-3, H-4, M-3, plus the F4 challenge).**
   - Derive the total from segment changes.
   - Switch to a "redistribution" message when the net change is small relative to gross movement, and cap absurd shares.
   - Cast dimensions to `VARCHAR` in SQL.
   - Break ties deterministically.
   - Normalize for segment size before the exporter prints "X% came from Y".
4. **Fix rule-config import (H-5, M-4, M-5, M-6).**
   - Surface columns the file lacks instead of re-pointing rules.
   - Seed widgets once per uploaded file.
   - Support several rules per type.
   - Reject non-finite numbers, bind SQL parameters, and type-check `DatasetProject.from_dict`.
5. **One error and escaping contract between core and every renderer (H-4, M-6, M-7, M-11, and the unhandled exceptions above).**
   - Core raises only `FilePulseError` subclasses: wrap `duckdb.Error`, `ValueError` and `TypeError` at module boundaries.
   - `run_drift_checks` turns a failing check into a WARNING finding instead of aborting.
   - The UI catches `FilePulseError` around every core call.
   - `Finding` text is treated as untrusted and escaped at each sink (Markdown today, HTML in the exporter).

   Fix M-1 (epsilon comparison) and M-10 (a real import guard) alongside these; each is a few lines.
