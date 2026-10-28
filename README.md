# FilePulse

[![CI](https://github.com/JosueFC/filepulse/actions/workflows/ci.yml/badge.svg)](https://github.com/JosueFC/filepulse/actions/workflows/ci.yml)

**Upload a CSV, set a few rules, and find out in plain language what is wrong with it and what changed since last time.**

FilePulse is a small web app for people who receive a data file every week or month and need to know whether they can trust it. It checks the file against rules you choose, compares it with the previous version, and produces one report: a verdict, the problems listed first in everyday words, and the technical detail tucked away for whoever wants it. The report downloads as a single HTML file you can send to a client.

**Live app:** _add the Streamlit Community Cloud URL here after deploying (see "Deploying")._

## What it does

1. **Load a CSV** and see its inferred column types. Delimiters are detected; messy files (wrong encoding, duplicate headers, ragged rows, binary files) get a plain error message instead of a crash.
2. **Describe the dataset**: which column is the primary key and the date, and which are dimensions (categories) and metrics (numbers). Save and re-load that setup as JSON.
3. **Profile it** with DuckDB: rows, columns, nulls and distinct values per column, metric statistics, duplicate keys, date range. The SQL used is shown.
4. **Run data quality rules**: uniqueness, not-null, minimum value, date freshness, null-rate limit, column presence, expected type, row-count range. Add as many rules of each type as you need; save and re-load them as JSON.
5. **Compare to a baseline** (the earlier file): schema changes, null-rate changes, row-volume changes, new or vanished category values, changes in the distribution of a metric, and a breakdown of *which segment* explains a metric's movement (adjusted for the overall trend, so a big segment that simply moved with everything else is not blamed).
6. **Read one report**: Pass / Warning / Fail verdict, counts, what needs attention, then everything that passed. **Download it as HTML.**

Results are tied to the inputs that produced them: change the file, the rules, the baseline or a threshold and the old result is marked out of date instead of silently staying on screen.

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
streamlit run streamlit_app.py

# 6. Run the tests (with a coverage report)
pytest --cov
```

To use the app without developing it, `pip install -r requirements.txt` is enough.

## Deploying (Streamlit Community Cloud)

The app is deployed from the GitHub repository; no server code is needed.

1. Sign in at [share.streamlit.io](https://share.streamlit.io) with the GitHub account that owns the repo and choose **Create app**.
2. Repository `JosueFC/filepulse`, branch `main`, main file path `streamlit_app.py`.
3. In **Advanced settings** choose Python 3.12 or 3.13. Dependencies come from `requirements.txt`.
4. Deploy, open the URL, and paste it into the "Live app" line above.

Uploads are capped at 25 MB (`.streamlit/config.toml`) because the free tier has about 1 GB of memory. Files are processed in memory for the current session and are not stored. Nothing persists between sessions.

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
├── streamlit_app.py   # Entry point (also what the hosted app runs).
├── requirements.txt   # Runtime deps for hosting; mirrors pyproject.toml.
├── .streamlit/        # Server settings (upload size cap).
├── CHANGELOG.md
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
- **Rule configuration is not persisted either**, for the same reason: `rules_to_json`/`rules_from_json` give a download/re-upload round-trip.

## Documentation

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): how the pieces fit, why DuckDB does the analytical work, how rules and drift checks are built.
- [`docs/adr/`](docs/adr): the decisions behind the design, one short record each.
- [`docs/validation-log.md`](docs/validation-log.md): how the drift thresholds were tuned and what they miss.
- [`docs/review-v0.3.md`](docs/review-v0.3.md) and [`docs/review-response-v0.3.md`](docs/review-response-v0.3.md): an independent review and what was done about each finding.
- [`docs/CONTRIBUTING.md`](docs/CONTRIBUTING.md): adding a rule type, and how CI works.
- [`docs/manual-testing.md`](docs/manual-testing.md): a click-through checklist.
- [`docs/acceptance.md`](docs/acceptance.md): the five MVP acceptance criteria, the evidence for each, and deviations from the scope of work.
- [`CHANGELOG.md`](CHANGELOG.md): what changed from v0.1 to v1.0.

## Roadmap

Deferred on purpose (the MVP scope was set in the project's statement of work):

- **Accounts and authentication**, and persistent storage of datasets and run history across sessions.
- **Snapshot history and trend charts** across more than two files.
- **Scheduled or automated re-checks** (email or webhook triggers).
- **Billing, subscriptions and usage limits.**
- **Cloud storage integrations** (Google Drive, Shopify, QuickBooks and similar).
- **Multivariate anomaly detection** (Isolation Forest) and change-point detection.
- **Browser-side processing** (DuckDB-Wasm).
- **Shareable report links** with access control.
- **Mobile layout polish.**

Found while building, not yet done: per-segment drift detection (a shift confined to a small slice is missed, see the validation log), and an optional date column so files without dates can skip the freshness rule.

## Development

- **Formatting**: `black .`
- **Linting**: `ruff check --fix .`
- **Tests**: `pytest` (with coverage: `pytest --cov`; CI requires 95% or more)
- **All at once**: `pre-commit run --all-files`
- **Adding a new rule type**: see [`docs/CONTRIBUTING.md`](docs/CONTRIBUTING.md) — a short, concrete walkthrough with a worked example.

## License

MIT.
