# FilePulse

[![CI](https://github.com/JosueFC/filepulse/actions/workflows/ci.yml/badge.svg)](https://github.com/JosueFC/filepulse/actions/workflows/ci.yml)

A Streamlit app for exploring, profiling, and monitoring file-based datasets (CSV, Parquet, JSON, and anything DuckDB can read). FilePulse points at a folder or a set of files, uses DuckDB as its analytical engine, and gives you fast summaries, column-level statistics, drift detection, and simple anomaly scoring — all through a lightweight web UI.

## Why

Ad-hoc file exploration usually means spinning up a notebook, writing the same profiling boilerplate, and eyeballing outputs. FilePulse packages that workflow into a repeatable app you can share with less-technical collaborators, while keeping the underlying logic pure and testable so it can also be reused from scripts, notebooks, or scheduled jobs.

## Current Status (`v0.4-reporting`)

What works today, end to end, in the Streamlit UI:

- **Upload a CSV** and see its inferred column schema (`app/core/ingestion.py`).
- **Configure a "dataset project"** — pick the primary key, date column, dimension columns, and metric columns from the uploaded file's columns, with validation against the actual schema (`app/core/config.py`). Export/import the configuration as JSON.
- **Profile the dataset via DuckDB** — row/column counts, per-column null and distinct stats, mean/std/min/max for metric columns, primary-key duplicate counts, and date-column min/max, with the underlying SQL visible in the UI (`app/core/profiler.py`).
- **Run configurable data quality rules** — all 8 rule types (uniqueness, not-null, min/max-style value checks, date freshness, null-rate thresholds, column presence, expected type, row count range) can be enabled, adjusted, and run against the file, rendering Pass/Warning/Fail results with an explanation and, where relevant, an offending row count and observed-vs-expected values (`app/core/rules/`). Rule configuration exports/imports as JSON, same pattern as the dataset config.

- **Compare to a baseline** — upload an earlier version of the file and run the whole drift suite in one call (schema, null-rate, row-volume, cardinality, and distribution drift, plus a segment breakdown of *where* a metric moved), shown as one report in the same Pass/Warning/Fail shape as rule results (`app/core/drift/`, `app/core/findings.py`).

- **One combined report** — a plain-language verdict, counts, problems first, and the technical detail collapsed, built from the profile, the rule results and the baseline comparison (`app/core/report.py`), downloadable as a single HTML file (`app/core/report_export.py`; see "Report export" below).

Drift defaults were tuned against seeded-problem and clean-control datasets; the evidence, expected-vs-actual results and known gaps are in [`docs/validation-log.md`](docs/validation-log.md).

Not yet built: anomaly scoring, multi-file support, and any real persistence layer (configs are JSON-file round-trips today, not database-backed — see "Known Limitations" below). See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for how the pieces fit together, why DuckDB does the analytical work instead of pandas, and how the rules engine's registry pattern works and how drift detection is built. See [`docs/CONTRIBUTING.md`](docs/CONTRIBUTING.md) for a step-by-step guide to adding a new rule type.

## Setup

Requires Python 3.10 or newer.

```bash
# 1. Clone
git clone https://github.com/JosueFC/filepulse.git
cd filepulse

# 2. Create a virtual environment
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate

# 3. Install with dev extras
pip install -e ".[dev]"

# 4. Install the pre-commit hooks
pre-commit install

# 5. Run the app
streamlit run app/ui/upload.py

# 6. Run the tests (with a coverage report)
pytest --cov
```

## Folder structure

```
filepulse/
├── app/
│   ├── core/          # Pure Python + SQL logic. No Streamlit imports.
│   │   ├── errors.py       # Shared FilePulseError base exception
│   │   ├── ingestion.py     # CSV loading + schema inference
│   │   ├── config.py        # Dataset project (column role) configuration
│   │   ├── profiler.py      # DuckDB-backed profiling
│   │   ├── sql_utils.py     # Shared SQL helpers
│   │   ├── findings.py      # Shared Finding base for rule + drift results
│   │   ├── report.py        # Unified report: verdict, sections, wording
│   │   ├── report_export.py # The report as one self-contained HTML file
│   │   ├── drift/            # Drift checks + one-call pipeline (pipeline.py)
│   │   └── rules/            # Data quality rules: schema, engine, results
│   └── ui/            # Streamlit pages and components. Thin layer
│       ├── upload.py         # Upload -> configure -> profile -> rules flow
│       ├── compare.py        # "Compare to baseline" drift section
│       ├── report.py         # The combined report screen + HTML download
│       ├── run_state.py      # Keeps a result only while its inputs are unchanged
│       └── findings_view.py  # Shared Finding rendering (Markdown-escaped)
├── .github/workflows/ # CI: pre-commit + tests (see docs/CONTRIBUTING.md)
├── scripts/           # Reproducible validation data + threshold study.
├── tests/             # Pytest suite (tests/data = validation CSVs). Covers `core` primarily;
│                      # UI code has its own AppTest-driven test file.
├── docs/
│   ├── ARCHITECTURE.md # Core/ui split, data flow, why DuckDB, rules engine.
│   ├── CONTRIBUTING.md # How to add a new rule type, step by step.
│   ├── manual-testing.md # Manual QA walkthrough of the whole app.
│   └── adr/           # Architecture Decision Records — one file per
│                      # significant decision, numbered sequentially.
├── pyproject.toml     # Project metadata, dependencies, tool config.
├── .pre-commit-config.yaml
├── .gitignore
└── README.md
```

The `core` / `ui` split is the load-bearing architectural choice — see [ADR-0001](docs/adr/0001-separate-core-from-ui.md) for the reasoning.

## Report export

The report can be downloaded as a single **HTML file** (the "Download report (HTML)" button under the verdict). Decision: HTML rather than PDF. It needs no extra libraries, opens offline in any browser, contains no scripts or external resources, escapes every value that came from the data, and the browser's *Print to PDF* gives a PDF when one is needed. The SOW's open question (HTML or PDF) is therefore settled as HTML; a native PDF export is not planned for the MVP.

## Known Limitations

- **Infinite values** (`inf`) in a numeric column are left out of the profile statistics and ignored by the drift checks; they are not flagged as a problem by themselves.
- **Tiny samples have little statistical power.** With a handful of rows the distribution check cannot tell a real shift from chance, so a total that moves a lot can still go unflagged; the volume and segment checks cover the rest.
- **A blank header cell is named `Unnamed: N`** (pandas' default), where N is the column position.
- **Rule and drift results are tied to their inputs.** Changing the file, config, rules, baseline or thresholds marks a shown result "out of date" until it is re-run.
- **Baselines are not stored.** "Compare to baseline" needs the earlier file re-uploaded each session; there is no history of past runs or saved baselines (same stand-in situation as configs).
- **Drift is blind to small, localized shifts.** A change confined to a small segment (a few percent of rows) is inside normal aggregate noise, so the distribution and volume checks do not see it; the Day 17 validation measured this (`docs/validation-log.md`, finding F4). Per-segment drift detection is future work.
- **Dataset project configuration is not persisted.** `app/core/config.py` defines a `DatasetProject` (primary key, date column, dimension columns, metric columns) with JSON export/import (`to_json`/`from_json`, `save_config`/`load_config`). This is a stand-in for real, database-backed persistence — there is no storage layer yet. A configuration only survives between sessions if the user manually downloads the JSON from the UI and re-uploads it later. Re-importing a saved config against a different file re-validates every referenced column against that file's schema, so a stale or mismatched config fails with a clear error rather than silently applying.
- **Rule configuration is not persisted either**, for the same reason. `app/core/rules/schema.py`'s `rules_to_json`/`rules_from_json` give the same JSON-download/re-upload round-trip for a whole rule configuration. No report exporter exists yet to turn a run's `RuleResult`s into a shareable artifact — results are only ever shown live in the UI.

## Development

- **Formatting**: `black .`
- **Linting**: `ruff check --fix .`
- **Tests**: `pytest` (with coverage: `pytest --cov=app`)
- **All at once**: `pre-commit run --all-files`
- **Adding a new rule type**: see [`docs/CONTRIBUTING.md`](docs/CONTRIBUTING.md) — a short, concrete walkthrough with a worked example.

## License

MIT.
