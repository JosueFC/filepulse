# MVP acceptance checklist

Maps the five acceptance criteria from the statement of work (section 6) to
evidence. Status is **Met**, **Met, with caveat**, or **Open** (needs something
from a person, not code). Update the Open rows before tagging `v1.0-mvp`.

| # | Criterion | Status |
|---|-----------|--------|
| 1 | Upload baseline + current CSV, get a full report without touching code | Met |
| 2 | At least 8 rule types run correctly on a real messy dataset, no false crashes | Met, with caveat |
| 3 | Drift flags one seeded change per category (schema, null-rate, cardinality, volume, distribution) | Met, with caveat |
| 4 | Non-technical reviewer understands the exported report unaided | **Open** |
| 5 | App live at a public Streamlit Community Cloud URL | Met once the check below is ticked |

## 1. Full report without touching code

Evidence: the whole flow (upload, configure columns, edit rules, compare to a
baseline, on-screen report, HTML download) is in the Streamlit UI.
`tests/test_ui_upload.py`, `tests/test_report.py` and `tests/test_report_export.py`
drive it with Streamlit's AppTest. Manual walkthrough: `docs/manual-testing.md`.

## 2. Eight rule types on a messy dataset

Evidence: all 8 rule types are implemented and tested individually
(`tests/test_rules_engine.py`) and together on the validation data
(`tests/test_validation_regression.py`, `docs/validation-log.md`). Edge cases
(inf, NaN, blanks, odd encodings, wide and empty files) are covered by
`tests/test_edge_cases.py` and `tests/test_error_paths.py`; none crash.

Caveat: the "bronze-sales exercise data" named in the SOW was not available to
this repository, so the messy dataset is the seeded synthetic retail extract in
`tests/data/`. A real wearable-health export was also loaded in the live app
and exposed one bug (date column defaulting to the first column), fixed in
1.0.0. Record any further real-data run here: ______

## 3. Seeded drift, one per category

Evidence (`tests/test_validation_regression.py`):

| Category | Seeded change | Detected |
|----------|---------------|----------|
| Schema | `units` renamed `quantity`; `unit_price` float to text | Yes |
| Null rate | `customer_email` null rate raised | Yes |
| Cardinality | new region "Online"; South and Store 28 vanish | Yes |
| Volume | 1,500 rows to a different count | Yes |
| Distribution | uniform 20% price rise on `revenue` | Yes (KS + effect size) |

Control month raises no drift findings (no false positives).

Caveat: a shift confined to one small segment is **not** detected by the
distribution check (known gap F4, pinned by
`test_known_gap_localized_shift_is_not_detected_by_distribution_drift`).
The effect-size default was tuned 0.10 to 0.07 after validation, as the SOW
anticipated for thresholds.

## 4. Non-technical reviewer (Open)

Needs a person. Send them the exported HTML report (generate one from the live
app with the sample files in `tests/data/`) and ask:

1. In your own words, what changed between the two files?
2. Which item would you look at first, and why?
3. Was any wording unclear or alarming without reason?

Reviewer: ______  Date: ______  Outcome: ______

## 5. Public URL

Live URL: https://filepulse.streamlit.app/

Verified from a logged-out browser (private window) on: ______
(upload `tests/data/sales_baseline.csv` and `sales_problem.csv`, run rules,
compare, download the HTML report).

## Deviations from the SOW

- **File size**: SOW assumes files under about 50 MB; the app caps uploads at
  25 MB. Measured peak memory is about 25 MB of RAM per MB of file for a
  baseline + current pair (about 520 MB at 12.7 MB each), so 25 MB pairs would
  exceed the free tier's roughly 1 GB (tier limit not independently verified).
- **Date column required**: files without a date column cannot skip the
  freshness rule yet; the app warns when no real date column is chosen.
- **Report format**: HTML only (SOW allowed HTML or PDF).
