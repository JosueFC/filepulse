"""UI error handling (Day 23): every message the page can show when something
goes wrong, driven through Streamlit's AppTest. The goal is that a bad input
produces a readable message on the page and never an exception.
"""

import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

APP_PATH = str(Path(__file__).resolve().parent.parent / "app" / "ui" / "upload.py")

CSV = b"""order_id,order_date,region,revenue
1,2024-01-15,West,100.5
2,2024-01-16,East,200.0
3,2024-01-17,West,150.25
"""


def _loaded() -> AppTest:
    at = AppTest.from_file(APP_PATH, default_timeout=30)
    at.run()
    at.file_uploader[0].set_value(("orders.csv", CSV, "text/csv"))
    at.run()
    return at


def _configured(metric: str | None = None) -> AppTest:
    at = _loaded()
    next(sb for sb in at.selectbox if sb.label == "Primary key column").set_value("order_id")
    next(sb for sb in at.selectbox if sb.label == "Date column").set_value("order_date")
    if metric:
        next(m for m in at.multiselect if m.label == "Metric columns").set_value([metric])
    at.run()
    next(b for b in at.button if b.label == "Build config").click()
    at.run()
    return at


def _uploader(at: AppTest, label: str):
    return next(u for u in at.file_uploader if u.label == label)


def _text(at: AppTest) -> str:
    parts = [e.value for e in at.error] + [w.value for w in at.warning]
    parts += [s.value for s in at.success] + [i.value for i in at.info]
    parts += [m.value for m in at.markdown]
    return "\n".join(parts)


def test_invalid_role_selection_is_explained_not_raised():
    at = _loaded()
    next(m for m in at.multiselect if m.label == "Dimension columns").set_value(["revenue"])
    next(m for m in at.multiselect if m.label == "Metric columns").set_value(["revenue"])
    at.run()
    next(b for b in at.button if b.label == "Build config").click()
    at.run()

    assert not at.exception
    assert any("Invalid configuration" in e.value for e in at.error)


def test_imported_config_that_is_not_json_is_a_warning():
    at = _loaded()
    _uploader(at, "Import a saved config (JSON) — optional").set_value(
        ("c.json", b"{not json", "application/json")
    )
    at.run()

    assert not at.exception
    assert any("Could not apply imported config" in w.value for w in at.warning)


def test_imported_config_naming_missing_columns_is_a_warning():
    at = _loaded()
    config = {
        "name": "x",
        "primary_key": "ghost",
        "date_column": "order_date",
        "dimension_columns": [],
        "metric_columns": [],
    }
    _uploader(at, "Import a saved config (JSON) — optional").set_value(
        ("c.json", json.dumps(config).encode(), "application/json")
    )
    at.run()

    assert not at.exception
    assert any("Could not apply imported config" in w.value for w in at.warning)


def test_config_is_dropped_when_a_file_without_its_columns_is_uploaded():
    at = _configured()
    assert any("is valid" in s.value for s in at.success)

    other = b"a,b\n1,2\n3,4\n"
    at.file_uploader[0].set_value(("other.csv", other, "text/csv"))
    at.run()

    assert not at.exception
    assert not any("is valid" in s.value for s in at.success)


def test_metric_summary_is_shown_when_a_metric_is_configured():
    at = _configured(metric="revenue")

    assert not at.exception
    assert "Metric summary" in _text(at)


def test_rule_config_that_is_not_json_is_a_warning():
    at = _configured()
    _uploader(at, "Import a saved rule configuration (JSON) — optional").set_value(
        ("r.json", b"[1, 2", "application/json")
    )
    at.run()

    assert not at.exception
    assert any("Could not load the imported rule configuration" in w.value for w in at.warning)


def test_rule_settings_that_contradict_each_other_are_reported():
    at = _configured()
    next(n for n in at.number_input if n.key == "rule_row_count_range_min_rows").set_value(100)
    next(c for c in at.checkbox if c.key == "rule_row_count_range_max_rows_enabled").set_value(True)
    at.run()
    next(n for n in at.number_input if n.key == "rule_row_count_range_max_rows").set_value(10)
    at.run()

    assert not at.exception
    assert any("must not exceed" in e.value for e in at.error)


def test_rule_engine_failure_is_shown_on_the_page(monkeypatch):
    from app.core.rules import engine

    def boom(*args, **kwargs):
        raise engine.RuleEngineError("simulated engine failure")

    monkeypatch.setattr(engine, "evaluate_rules", boom)
    at = _configured()
    next(b for b in at.button if b.label == "Run rules").click()
    at.run()

    assert not at.exception
    assert any("Could not evaluate rules" in e.value and "simulated" in e.value for e in at.error)


def test_unreadable_baseline_is_shown_as_an_error():
    at = _configured()
    _uploader(at, "Baseline CSV").set_value(("b.csv", bytes(range(256)), "text/csv"))
    at.run()
    next(b for b in at.button if b.label == "Compare to baseline").click()
    at.run()

    assert not at.exception
    assert any("Could not load baseline" in e.value for e in at.error)


def test_drift_failure_is_shown_on_the_page(monkeypatch):
    from app.core.errors import FilePulseError
    from app.ui import compare

    def boom(*args, **kwargs):
        raise FilePulseError("simulated drift failure")

    monkeypatch.setattr(compare, "run_drift_checks", boom)
    at = _configured()
    _uploader(at, "Baseline CSV").set_value(("b.csv", CSV, "text/csv"))
    at.run()
    next(b for b in at.button if b.label == "Compare to baseline").click()
    at.run()

    assert not at.exception
    assert any("Could not run drift checks" in e.value for e in at.error)


def test_identical_baseline_reports_no_drift():
    at = _configured()
    _uploader(at, "Baseline CSV").set_value(("b.csv", CSV, "text/csv"))
    at.run()
    next(b for b in at.button if b.label == "Compare to baseline").click()
    at.run()

    assert not at.exception
    assert any("No drift detected" in s.value for s in at.success)


# --- Date column defaults (found while testing the hosted app) -------------------


def test_date_column_defaults_to_the_first_column_that_holds_dates():
    at = _loaded()  # order_id, order_date, region, revenue

    date_sb = next(sb for sb in at.selectbox if sb.label == "Date column")

    assert date_sb.value == "order_date"
    assert not any("not as dates" in c.value for c in at.caption)


def test_a_file_without_dates_warns_and_does_not_default_the_freshness_rule_on():
    no_dates = b"user_id,heart_rate,activity\n1,60,Active\n2,70,Sedentary\n"
    at = AppTest.from_file(APP_PATH, default_timeout=30)
    at.run()
    at.file_uploader[0].set_value(("fit.csv", no_dates, "text/csv"))
    at.run()
    next(b for b in at.button if b.label == "Build config").click()
    at.run()

    assert not at.exception
    assert any("not as dates" in c.value for c in at.caption)
    freshness = next(c for c in at.checkbox if c.key == "rule_max_date_age_enabled")
    assert freshness.value is False
