# Response to the independent review of `v0.3-drift-detection`

Source: `docs/review-v0.3.md` (22 findings). Each finding was reproduced or
checked against the code, then accepted, partly accepted or deferred. Every
accepted finding has at least one regression test (`tests/test_review_v03.py`
for core, `tests/test_ui_upload.py` and `tests/test_smoke.py` for UI and
architecture). Test count went from 219 to 264.

| ID | Decision | What changed |
|---|---|---|
| C-1 | Accepted | Results carry a fingerprint of file, config, rules, baseline and thresholds; shown only while it matches, otherwise "out of date". The test that codified the bug was rewritten. |
| H-1 | Accepted | `min_value` fails/warns on non-numeric values; drift distribution and segment contribution coerce, and refuse (as a WARNING finding) when >10% is non-numeric. Profiler stats for text columns unchanged (None). |
| H-2 | Accepted | `canonical_text` normalises values before cardinality comparison. |
| H-3 | Accepted | fsum totals, redistribution detection and wording. |
| H-4 | Accepted | Segment contribution guarded; dimensions normalised to text; schema drift reports the type change. |
| H-5 | Accepted | Imported rules naming a missing column are skipped with a warning naming the column. |
| H-6 | Accepted | Ingestion rejects headers that collide ignoring case/whitespace. |
| M-1 | Accepted | Epsilon (1e-9) in null-rate and volume threshold comparisons. |
| M-2 | Partly accepted | Future dates are ignored (and reported). Non-ISO date parsing in rules/profiler deferred; date inference now probes 200 values so ambiguous columns stay `string`. |
| M-3 | Accepted | Deterministic segment sort key. |
| M-4 | Accepted | Imported values seeded once per imported file; user edits persist. The same once-only rule now applies to all rule widgets (the "expected type" widget had the same overwrite bug). |
| M-5 | Accepted (Day 19b) | The rule editor holds any number of rules per type ("Add another ... rule" / "Remove this rule"); imports load all of them; rule IDs are made unique. |
| M-6 | Accepted | NaN/Infinity rejected, type checks on config JSON, null-rate input is a float percentage (no rounding), broader exception handling in UI. |
| M-7 | Accepted | Markdown/LaTeX escaping at the render sink and for file/project names. Verified with AppTest on the escaped string; not re-run in a real browser. |
| M-8 | Accepted | integer<->float and empty-column type changes are WARNING, not FAIL. |
| M-9 | Partly accepted | `st.cache_data` on load and profile, cheaper date probing. Type inference of very large free-text columns not otherwise optimised. |
| M-10 | Accepted | Boundary test now scans `app/core` imports with `ast`. |
| M-11 | Accepted | Duplicate/colliding headers are an `IngestionError`. |
| L-1 | Accepted | Single-column CSVs load; `NA` is no longer null; date probe (see M-2). `1/2` and `May` heuristics partly covered by the probe. |
| L-2 | Accepted | NULL keys excluded from uniqueness and PK duplicate counts. |
| L-3 | Partly accepted | Listed cardinality values capped at 10 with "and N more". Config-time warning for ID-like dimensions deferred. |
| L-4 | Accepted | Role overlaps rejected; pass finding IDs are `<type>::pass`, unique. |
| L-5 | Partly accepted | `streamlit>=1.60`. A lock file is deferred. |
| L-6 | Accepted | ARCHITECTURE claims corrected; ADR links fixed (`0001-separate-core-from-ui.md`). |

## Done after the first response (Day 19b)

- **Excess-vs-proportional segment attribution**: each segment now has `expected_change` and `excess_change`, and the finding names the most unusual mover next to the raw top contributor (ARCHITECTURE 5.4).

- **Multiple rules per rule type in the UI** (M-5), built at the user's request.

## Deferred, with reasons

- **Non-ISO date parsing in rules/profiler**, **dimensions-as-text ingestion**, **config-time cardinality warning**, **lock file**.

## Disagreements

None outright. M-7 is rated Medium by the reviewer and High once an HTML export exists; it is fixed now so the export (Day 21) starts safe.
