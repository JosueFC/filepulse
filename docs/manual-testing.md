# Manual Testing Guide

FilePulse has an automated UI smoke test (`tests/test_ui_upload.py`, driven
via Streamlit's `AppTest` framework) covering the core interactions — but
some things are only really checkable by looking at the running app:
layout, visual clarity of Pass/Warning/Fail results, and the actual
file-picker/download UX a browser provides. This doc is the manual
equivalent of that automated test, plus a few things it can't cover.

## Setup

```bash
streamlit run app/ui/upload.py
```

A small CSV to test with (save as `orders.csv`):

```csv
order_id,order_date,region,product,revenue,units
1,2024-01-15,West,Widget,100.50,3
2,2024-01-16,East,Gadget,200.00,5
3,2024-01-17,West,Widget,150.25,4
3,2024-01-18,West,Widget,999.00,1
4,2024-01-19,East,Gadget,-5.00,2
```

This fixture is deliberately imperfect — it has one duplicated `order_id`
(3), one negative `revenue`, and dates far enough in the past to fail a
30-day freshness check — so you can see both Pass and Fail results without
editing anything.

## 1. Upload and schema inference

1. Open the app. You should see "Waiting for a file to be uploaded."
2. Upload `orders.csv`.
3. **Expect**: a success message with the row/column count, an "Inferred
   schema" table (6 rows, one per column, with types `integer`, `string`,
   `string`, `string`, `float`, `integer`), and a "Preview" table showing
   the raw data.
4. Try uploading a non-CSV file, or an empty file — confirm you get a
   clear red error message, not a raw traceback.

## 2. Configure the dataset project

1. Set **Primary key column** to `order_id`, **Date column** to
   `order_date`, **Dimension columns** to `region` and `product`,
   **Metric columns** to `revenue` and `units`.
2. Click **Build config**.
3. **Expect**: "Configuration ... is valid," a JSON preview of the config,
   and a **Download config as JSON** button. Save that file — you'll use
   it in step 6.
4. Change a selection (e.g. pick a different primary key) — the profiler
   and rules sections below should update accordingly once you click
   **Build config** again.

## 3. Profiler report

Right after building the config, confirm you see:

- Row and column count metrics.
- A column summary table (null count, null rate, distinct count per
  column).
- A metric summary table (mean/std/min/max for `revenue` and `units`).
- Primary key duplicate counts — should show **1 duplicated key value, 2
  rows involved** (the two `order_id = 3` rows).
- A date range section with min/max dates and an unparseable-date count.
- An expandable **"View SQL used"** section — open it and confirm the SQL
  text is readable, not obfuscated.

## 4. Data quality rules — defaults and results

1. Scroll to **Data quality rules**. You should see 8 collapsed sections:
   Uniqueness, Not null, Minimum value, Maximum date age, Null rate
   threshold, Column presence, Expected data type, Row count range.
2. Open a few and confirm sensible defaults: **Uniqueness** and **Not
   null** should default to enabled on `order_id`; **Minimum value** and
   **Null rate threshold** should default to *disabled* (no universal
   default makes sense for these); **Maximum date age** should default to
   enabled on `order_date` with a 30-day threshold.
3. Click **Run rules**.
4. **Expect** to see, among the results:
   - A **FAIL** for uniqueness on `order_id` mentioning **2 offending
     row(s)**.
   - A **PASS** for not-null on `order_id`.
   - A **FAIL** for max date age on `order_date` (the fixture's dates are
     old).
5. Enable **Minimum value** on `revenue` with a minimum of `0`, then click
   **Run rules** again. **Expect** a FAIL mentioning **1 offending
   row(s)** (the `-5.00` revenue).
6. Toggle any *unrelated* widget elsewhere on the page (e.g. expand a
   different rule's section) without re-clicking "Run rules." **Expect**
   the previous results to remain visible — they should not vanish just
   because some other part of the page re-rendered.

## 5. Rule configuration JSON round-trip

1. With a few rules enabled and their thresholds adjusted from the
   defaults, click **Download rule configuration as JSON**. Save the file.
2. Refresh the page (or open a new browser tab to the app) and re-upload
   `orders.csv`, rebuild the dataset config as in step 2.
3. Under **Data quality rules**, use **Import a saved rule configuration
   (JSON)** to upload the file from step 1.
4. **Expect**: a "Loaded N rule(s) from the imported configuration"
   message, and — this is the part worth checking carefully — the
   checkboxes, column pickers, thresholds, and severities should now
   match exactly what you saved, not the original defaults. Any rule type
   *not* present in the imported file should show as disabled.
5. Click **Run rules** and confirm the results reflect the imported
   configuration (e.g. if you imported a `min_value` of 50, the results
   should judge against 50, not 0).

## 6. Stale-config handling

1. Upload a *different* CSV with different column names (e.g. drop the
   `revenue` column, or rename `order_id`).
2. Try importing the dataset-config JSON from step 2 (§2) against this
   new file.
3. **Expect**: a clear warning that the imported config doesn't match this
   file's columns — not a crash, and not a silent misapplication.
4. Repeat with a rule-configuration JSON that references a column not
   present in the new file, and confirm the same graceful handling.

## 7. Severity and status mapping

1. Set a rule's severity to **warning** instead of the default **error**,
   configure it so it will fail (e.g. `min_value` higher than any actual
   value), and run rules.
2. **Expect**: the result renders as **WARNING** (yellow), not **FAIL**
   (red) — confirming severity actually changes the rendered status, not
   just a label.

## 8. Compare to baseline

1. With a valid config built, scroll below the rule results to **Compare
   to baseline** and upload an earlier/different version of the CSV
   (e.g. delete some rows, change a value's type, add a new region).
2. **Expect**: "Compare to baseline" button appears; before clicking, no
   report is shown.
3. Click it. **Expect**: counts for Findings / Failures / Checks clean,
   then a "Drift report" with red FAIL banners first (removed columns,
   type changes), yellow WARNINGs next, green PASS banners last. A
   metric-driven change shows a line like "71% of the decline in revenue
   ... came from region=West".
4. Change a threshold under **Drift thresholds**, click the button again.
   **Expect**: the report updates.
5. Remove the baseline file. **Expect**: report disappears and the
   "Waiting for a baseline" message returns.

## What automated tests already cover

If you just want to confirm nothing's broken after a change, `pytest` and
`tests/test_ui_upload.py` specifically cover: the app boots cleanly with
no file uploaded, the full upload → configure → profile flow completes
without exceptions, all 8 rule types render as expected, running rules
produces both Pass and Fail results, results survive an unrelated rerun,
the rule config download button appears, and importing a saved rule
config actually changes the widget state (not just shows a success
message). This document exists for what those checks don't cover —
visual/UX confirmation and anything requiring a real browser session.

## Day 19 additions (review fixes)

1. Run the rules, then change any rule's severity: the results must be replaced by an "out of date" notice until you click **Run rules** again.
2. Run a comparison, then upload a different baseline or change a drift threshold: same "out of date" notice.
3. Import a rule configuration, edit a value (e.g. the minimum), then touch another widget: your edit must stay.
4. Import a rule file naming a column the CSV lacks: a warning names the column; nothing is silently re-pointed.
5. Use a CSV whose region value is `**x** $y$ [a](b)`: the report shows it literally.
6. In the rule editor open "Not null", click **Add another not null rule**: a second rule appears on an unused column. Run the rules: both results show. **Remove this rule** deletes it.
7. Save the rule configuration with two not-null rules, re-import it: both load.
8. Run a comparison where one big segment grows with the total: the finding says it is "moving in line with the overall trend" and names the most unusual mover.

## Day 20: the report

1. Build a config. Before running anything the **Report** shows "No checks have been run yet." and says which parts are missing.
2. Run the rules and compare against a baseline: one verdict banner, three counts, problems listed first in plain words, "Passed checks" collapsed, technical numbers in small grey text.
3. Hand the screen to someone who has not seen FilePulse: can they say what is wrong, and what changed, without help? That is the definition of done for this screen.
4. Change a rule or a threshold: the report drops the stale part and says so.

## Day 21: the export

1. Run rules (and optionally a comparison), click **Download report (HTML)**.
2. Open the downloaded file by double-clicking it, outside the app, with no internet: it should look like the on-screen report (verdict, counts, problems first).
3. Expand "Passed checks"; try your browser's Print to PDF.
4. A CSV whose region value is `<b>x</b>` must appear as literal text in the file.

## Day 22: awkward files

Upload each of these and confirm you get a plain message (or a sensible report), never a stack trace:
1. An empty file, and a file with only a header row.
2. A spreadsheet saved as `.xlsx` and renamed `.csv` (message about NUL bytes / not plain text).
3. An Excel "CSV" saved with accents and not as UTF-8 (message tells you to use "CSV UTF-8").
4. A file with one column, a column that is completely blank, and a column containing `inf`.
5. A baseline whose column names differ only by capital letters (reported as removed/new columns).
