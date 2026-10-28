# Validation Log

Day 17: running the full pipeline (profiler + rules + drift) against
realistic messy data, comparing what happened with what was expected, and
tuning defaults on the evidence.

## Data used

No real dataset was available in this environment, so the validation uses a
**synthetic retail-sales extract with problems seeded on purpose**, modelled
on a bronze-sales table (`order_id, order_date, store, region, category,
units, unit_price, revenue, customer_email`). It is generated
deterministically by `scripts/make_validation_data.py` and the three CSVs
are committed in `tests/data/`:

| File | Rows | What it is |
|---|---|---|
| `sales_baseline.csv` | 1,500 | A normal month (January). |
| `sales_control.csv` | 1,410 | The next normal month. Same process, fresh random draws, ~6% fewer rows. **Nothing is wrong with it**, so any drift finding on it is a false positive. |
| `sales_problem.csv` | 929 | The same next month with seven problems seeded (below). |

Project config used: primary key `order_id`, date `order_date`, dimensions
`store, region, category`, metrics `revenue, units`.

**Important limitation.** The noise in this data is the noise of my
simulator (sampling noise, a weekend bump, lognormal prices). It is a fair
test of statistical behaviour, but it is not a measurement of any real
business's month-to-month variation. Thresholds that depend on business
variation (notably volume) are therefore left alone, and everything here
should be re-checked on a real extract (see the last section).

## Expected vs. actual (default thresholds, before any tuning)

Rules run: `order_id` unique, `revenue >= 0`, `customer_email` null rate
<= 5%, `units` present, `unit_price` inferred type = float.

| # | Seeded problem | Expected | Actual | Result |
|---|---|---|---|---|
| 0 | *Control month, nothing wrong* | no findings | all rules pass; all 5 drift checks PASS (volume -6.0%, within 10%) | OK, 0 false positives |
| 1 | ~30% of rows dropped (1,500 -> 929) | volume drift | `volume:row_count` WARNING, -38.1% | detected |
| 2 | 25 order_ids duplicated | uniqueness fails | FAIL, 46 offending rows = 23 duplicated ids x 2 (2 of the 25 seeded ids were Store 28 rows, removed with that store) | detected, count verified against pandas |
| 3 | `customer_email` nulls 2% -> ~18% | null-rate drift + rule | drift WARNING (2.1% -> 17.5%, +15.5 pts); rule FAIL (17.5% vs 5% limit) | detected |
| 4 | Store 14 x Furniture sold at 45% of normal price | distribution drift | **no distribution drift** (`distribution::pass`) | **missed (F4)** |
| 5 | 6 negative revenues (refunds leaking in) | min-value fails | FAIL, 6 rows | detected |
| 6 | New region "Online"; Store 28 / South vanish | cardinality drift | `cardinality:region` (new Online, gone South), `cardinality:store` (gone Store 28) | detected |
| 7 | `units` renamed `quantity`; `unit_price` becomes text like `$12.50` | schema drift | `schema:removed:units` FAIL, `schema:added:quantity` WARNING, `schema:type:unit_price` FAIL (float -> string); type rule FAIL | detected |

Summary: 6 of 7 seeded problems detected on the first run with default
thresholds; 0 false positives on the control month; 1 miss.

## Findings

- **F1: the suite behaves on clean data.** The control month, with ordinary
  variation, produced no warning or failure from any drift check. (Pinned by
  `test_clean_next_month_raises_no_drift_findings`.)
- **F2: the pipeline tolerates schema change.** `profile_dataset` on the
  problem file with a project naming `units` raises `ConfigError` (correct
  for the single-file flow). `run_drift_checks` narrows the project and
  reports it as a schema finding instead. Confirmed on real mismatch.
- **F3: the 0.1 distribution effect-size default was too conservative**
  (found while investigating F4; see decision D1).
- **F4: a localized shift is invisible to aggregate checks.** One store x
  category is about 4.5% of rows. Pricing it at 45% moves total revenue by
  about -6.3% (natural month-to-month change in total revenue in the clean
  simulation: mean 3.2%, max 9.4%) and the KS statistic by only 0.038 (clean
  max 0.055). Both are inside normal noise, so no threshold could catch it
  without false positives. It is a *design* limit, not a tuning problem.
  Segment contribution did name Store 14 / West / Furniture as the top
  segment in the problem run, but only because the volume drop triggered it,
  and that segment is also simply the largest by revenue, so the output
  cannot distinguish "discounted" from "lost its share of the volume".
  Recorded as a known gap; pinned by
  `test_known_gap_localized_shift_is_not_detected_by_distribution_drift`.
  Follow-up idea (not built): a per-segment mean/distribution comparison.
- **F5: contribution labels repeat redundant dimensions.** `region` is fully
  determined by `store` in this data, so labels read `store=Store 14,
  region=West, category=Furniture`. Harmless; the cure is choosing
  dimensions that are not functionally dependent. No code change.

## Threshold decisions

All numbers come from `scripts/threshold_study.py` (output pasted below).

### D1. Distribution effect-size threshold: 0.10 -> **0.07** (changed)

* **Before:** `DEFAULT_EFFECT_SIZE_THRESHOLD = 0.1`.
* **Evidence:** across 40 clean month pairs (n = 1,500 each) the largest KS
  `D` was 0.055 and the mean 0.032. When *every* price rose 20%, mean `D`
  was only 0.099, so with a 0.1 guard that clearly real shift was reported
  just 52.5% of the time (200 simulated pairs), even though p < 0.001. A
  10% rise has `D` ~ 0.06.
* **After:** 0.07 sits 27% above the largest clean `D` seen. Over 200 clean
  pairs the false-positive rate stays **0.0%** (same as before), while
  detection of the 20% shift rises from **52.5% to 98.0%**; a 10% shift is
  caught 29% of the time (was 1%); a 5% shift 4% (was 0%).
* **Why not lower:** 0.06 starts producing false positives (1.0% of clean
  pairs) for little extra detection of anything that matters at 10%.
* **Caveat:** at small n (300 per side) false positives are about 4%
  regardless of the guard, because the p-value is the binding gate there.
* **Regression:** `test_default_threshold_flags_a_uniform_20_percent_price_rise`
  uses the committed files (control x 1.2 gives `D` = 0.088, p ~ 2e-5);
  verified to fail if the default is put back to 0.1.

### D2. Null-rate threshold: 0.10 (**unchanged**)

* The sample-size study shows a fixed absolute threshold has a hidden
  dependency on n and base rate. A 5-point threshold would be fine for the
  2% `customer_email` column at n = 1,500 (noise max 1.0 pt) but flags a
  30%-null column 25.4% of the time on clean data at n = 200 (8.3% at
  n = 500). At 10 points those drop to 2.7% and 0.1%.
* The seeded +15.5-point jump is caught at 10 points. A smaller jump (say
  +7 points) would be missed on big files, but the cost of a noisy default
  across small files was judged worse than that miss. Left at 0.10; the UI
  exposes the threshold for anyone who wants it tighter.
* Follow-up idea (not built): scale the threshold by sample size
  (binomial standard error) instead of a fixed number of points.

### D3. Volume threshold: 0.10 (**unchanged**)

* The only evidence is the 6% row-count difference I chose when writing the
  simulator, which is circular. There is no honest basis for moving it.
  Re-tune on real extracts: look at the ratio of row counts across a dozen
  historical periods.

### D4. Significance level alpha: 0.05 (**unchanged**)

* Clean KS tests reached p < 0.05 in 1 of 40 pairs (2.5%) and in 4% of
  n = 300 pairs, consistent with alpha. Nothing to adjust.

## Raw study output

```text
[clean x40, n=1500/1500]
  null-rate |delta| (customer_email ~2%): max 1.00 pts, mean 0.40
  KS D on revenue: max 0.055, mean 0.032; p<0.05 in 1/40
[null-rate false-positive rate vs sample size, 2000 clean pairs each]
  n=200   base rate 2%: flagged at 10pts 0.0%, at 5pts 0.1%
  n=200   base rate 30%: flagged at 10pts 2.7%, at 5pts 25.4%
  n=500   base rate 2%: flagged at 10pts 0.0%, at 5pts 0.0%
  n=500   base rate 30%: flagged at 10pts 0.1%, at 5pts 8.3%
  n=1500  base rate 2%: flagged at 10pts 0.0%, at 5pts 0.0%
  n=1500  base rate 30%: flagged at 10pts 0.0%, at 5pts 0.3%
[KS D on revenue when ALL prices scale by x (n=1500/1500, mean of 40 runs)]
  x1.00: D mean 0.032 (min 0.017), p<0.05 in 1/40
  x1.03: D mean 0.034 (min 0.018), p<0.05 in 5/40
  x1.05: D mean 0.040 (min 0.015), p<0.05 in 8/40
  x1.08: D mean 0.050 (min 0.023), p<0.05 in 20/40
  x1.10: D mean 0.059 (min 0.031), p<0.05 in 26/40
  x1.20: D mean 0.099 (min 0.063), p<0.05 in 40/40
[ONE segment (Store 14 x Furniture, ~4.5% of rows) priced at 45% of normal]
  KS D mean 0.038 (max 0.055); total revenue effect -6.3%
  natural month-to-month |change in total revenue| (clean): mean 3.2%, max 9.4%
[distribution drift detection rate (p<0.05 AND D>thr); 200 pairs each, n=1500/1500]
  scale   thr=0.10  thr=0.08  thr=0.07  thr=0.06
  clean       0.0%      0.0%      0.0%      1.0%
  x1.05       0.0%      1.0%      4.0%     11.5%
  x1.10       1.0%     14.5%     29.0%     50.0%
  x1.20      52.5%     86.0%     98.0%    100.0%
  x1.30     100.0%    100.0%    100.0%    100.0%
  clean, n=300/300 false positives: thr=0.10: 4.0%, thr=0.08: 4.0%, thr=0.07: 4.0%, thr=0.06: 4.0%
```

## Regression tests

`tests/test_validation_regression.py` (9 tests) runs on the committed CSVs
and recomputes every expected number independently in pandas:

* control month: zero drift findings, all rules pass;
* profiler counts match the files;
* rules catch duplicates (46 rows), negatives (6), nulls (17.5%), type change;
* drift suite finds every detectable seeded problem (schema, null rate,
  volume, cardinality) with rates recomputed from the raw frames;
* segment contribution matches an independent pandas groupby;
* distribution default flags a 20% rise, ignores 10% and noise;
* the known gap (F4) is pinned so a future fix is a deliberate change.

## Repeating this on real data

1. Put two or three real extracts in a folder: a normal period, the next
   normal period, and (if you have one) a period you know had trouble.
2. In the app, upload the later file, build the config, run rules, then add
   the earlier one under "Compare to baseline".
3. Judge by the control rule: any drift finding between two periods you
   consider normal is a false positive. Adjust the thresholds in the UI and
   record the before/after in this file, as above.
