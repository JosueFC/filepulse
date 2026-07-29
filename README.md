# FilePulse

A Streamlit app for exploring, profiling, and monitoring file-based datasets (CSV, Parquet, JSON, and anything DuckDB can read). FilePulse points at a folder or a set of files, uses DuckDB as its analytical engine, and gives you fast summaries, column-level statistics, drift detection, and simple anomaly scoring — all through a lightweight web UI.

## Why

Ad-hoc file exploration usually means spinning up a notebook, writing the same profiling boilerplate, and eyeballing outputs. FilePulse packages that workflow into a repeatable app you can share with less-technical collaborators, while keeping the underlying logic pure and testable so it can also be reused from scripts, notebooks, or scheduled jobs.

## Setup

Requires Python 3.10 or newer.

```bash
# 1. Clone
git clone https://github.com/your-org/filepulse.git
cd filepulse

# 2. Create a virtual environment
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate

# 3. Install with dev extras
pip install -e ".[dev]"

# 4. Install the pre-commit hooks
pre-commit install

# 5. Run the app
streamlit run app/ui/home.py

# 6. Run the tests
pytest
```

## Folder structure

```
filepulse/
├── app/
│   ├── core/          # Pure Python + SQL logic. No Streamlit imports.
│   │                  # Profiling, drift detection, DuckDB queries,
│   │                  # anomaly scoring — importable from anywhere.
│   └── ui/            # Streamlit pages and components. Thin layer
│                      # that calls into `core` and renders results.
├── tests/             # Pytest suite. Covers `core` primarily;
│                      # UI code is validated manually / via smoke tests.
├── docs/
│   └── adr/           # Architecture Decision Records — one file per
│                      # significant decision, numbered sequentially.
├── pyproject.toml     # Project metadata, dependencies, tool config.
├── .pre-commit-config.yaml
├── .gitignore
└── README.md
```

The `core` / `ui` split is the load-bearing architectural choice — see [ADR-0001](docs/adr/0001-separate-core-from-ui.md) for the reasoning.

## Development

- **Formatting**: `black .`
- **Linting**: `ruff check --fix .`
- **Tests**: `pytest` (with coverage: `pytest --cov=app`)
- **All at once**: `pre-commit run --all-files`

## License

MIT.
