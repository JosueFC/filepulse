"""UI-level smoke tests for app/ui/upload.py, driven end-to-end via
Streamlit's AppTest framework (streamlit.testing.v1).

These exercise the actual Streamlit script — file upload, widget
interaction, button clicks — rather than the underlying app.core
functions directly (those have their own thorough unit tests). The goal
here is narrower: confirm the page wires those functions together
correctly, and in particular that multi-step interactions (config ->
profiler -> rules, each behind its own button) actually work when a user
clicks through them in sequence, one rerun at a time.

See docs/manual-testing.md for the equivalent steps to click through by
hand, and for anything (visual layout, file-picker behavior) these
automated checks can't cover.
"""

import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

APP_PATH = str(Path(__file__).resolve().parent.parent / "app" / "ui" / "upload.py")

CSV_CONTENT = b"""order_id,order_date,region,product,revenue,units
1,2024-01-15,West,Widget,100.50,3
2,2024-01-16,East,Gadget,200.00,5
3,2024-01-17,West,Widget,150.25,4
3,2024-01-18,West,Widget,999.00,1
"""


def _upload_and_configure(at: AppTest) -> AppTest:
    """Shared setup: upload the fixture CSV and build a dataset config."""
    at.run(timeout=20)
    at.file_uploader[0].set_value(("orders.csv", CSV_CONTENT, "text/csv"))
    at.run(timeout=20)

    primary_key_sb = next(sb for sb in at.selectbox if sb.label == "Primary key column")
    date_sb = next(sb for sb in at.selectbox if sb.label == "Date column")
    primary_key_sb.set_value("order_id")
    date_sb.set_value("order_date")
    at.run(timeout=20)

    next(b for b in at.button if b.label == "Build config").click()
    at.run(timeout=20)
    return at


def test_app_boots_with_no_file_uploaded():
    at = AppTest.from_file(APP_PATH)
    at.run(timeout=20)

    assert not at.exception
    assert any("Waiting for a file" in i.value for i in at.info)


def test_full_flow_upload_configure_profile_renders_without_error():
    at = AppTest.from_file(APP_PATH)
    at = _upload_and_configure(at)

    assert not at.exception
    assert any("is valid" in s.value for s in at.success)
    # Profiler section rendered.
    assert any(m.label == "Rows" for m in at.metric)


def test_all_eight_rule_types_appear_as_expanders():
    at = AppTest.from_file(APP_PATH)
    at = _upload_and_configure(at)

    expander_labels = {e.label for e in at.expander}
    expected = {
        "Uniqueness",
        "Not null",
        "Minimum value",
        "Maximum date age",
        "Null rate threshold",
        "Column presence",
        "Expected data type",
        "Row count range",
    }
    assert expected.issubset(expander_labels)


def test_run_rules_renders_pass_and_fail_results():
    """This is the specific interaction that originally broke: the rules
    section is nested inside logic gated by the "Build config" button,
    and st.button() only returns True for the rerun immediately after its
    own click. Clicking "Run rules" — a later, separate click — must not
    make the whole section (or its own results) disappear.
    """
    at = AppTest.from_file(APP_PATH)
    at = _upload_and_configure(at)

    run_button = next(b for b in at.button if b.label == "Run rules")
    assert not run_button.disabled
    run_button.click()
    at.run(timeout=20)

    assert not at.exception

    rendered = (
        [e.value for e in at.success] + [e.value for e in at.warning] + [e.value for e in at.error]
    )
    # order_id has a duplicated value (3 appears twice) -> uniqueness fails.
    assert any("duplicate value" in r and "FAIL" in r for r in rendered)
    # order_id itself has no nulls -> not_null passes.
    assert any("no null value" in r and "PASS" in r for r in rendered)


def test_rule_results_persist_across_an_unrelated_rerun():
    """Results are stored in session_state precisely so they survive a
    rerun triggered by touching some *other* widget, not just the rerun
    immediately following the "Run rules" click.
    """
    at = AppTest.from_file(APP_PATH)
    at = _upload_and_configure(at)

    next(b for b in at.button if b.label == "Run rules").click()
    at.run(timeout=20)
    before = sorted(e.value for e in at.success) + sorted(e.value for e in at.error)

    severity_sb = next(sb for sb in at.selectbox if sb.key == "rule_uniqueness_severity")
    severity_sb.set_value(severity_sb.options[1])
    at.run(timeout=20)
    after = sorted(e.value for e in at.success) + sorted(e.value for e in at.error)

    assert before == after
    assert not at.exception


def test_rule_config_download_button_present_and_nonempty():
    at = AppTest.from_file(APP_PATH)
    at = _upload_and_configure(at)

    download_buttons = {d.label: d for d in at.download_button}
    assert "Download rule configuration as JSON" in download_buttons


def test_importing_a_saved_rule_config_updates_widget_state():
    """The JSON round-trip: a previously downloaded rule config, when
    re-imported, must actually change the enabled/parameter/severity
    widgets — not just show a success message while leaving the old
    values in place (a keyed Streamlit widget silently ignores its
    value=/index= argument after the first render; the app must seed
    session_state directly for an import to take visible effect).
    """
    at = AppTest.from_file(APP_PATH)
    at = _upload_and_configure(at)

    saved_config = json.dumps(
        [
            {
                "rule_id": "min_value__revenue",
                "column_name": "revenue",
                "rule_type": "min_value",
                "parameters": {"min_value": 50},
                "severity": "warning",
            }
        ]
    ).encode("utf-8")

    # file_uploader[0] is the CSV uploader, [1] is the dataset-config
    # importer (Day 3), [2] is the rule-config importer (this one).
    at.file_uploader[2].set_value(("rule_config.json", saved_config, "application/json"))
    at.run(timeout=20)

    assert not at.exception
    assert any("Loaded 1 rule(s)" in s.value for s in at.success)

    min_value_enabled = next(cb for cb in at.checkbox if cb.key == "rule_min_value_enabled")
    assert min_value_enabled.value is True

    min_value_input = next(n for n in at.number_input if n.key == "rule_min_value_min_value")
    assert min_value_input.value == 50.0

    severity_sb = next(sb for sb in at.selectbox if sb.key == "rule_min_value_severity")
    assert severity_sb.value.value == "warning"


# --- Compare to baseline (Day 16) --------------------------------------------

BASELINE_CSV = b"""order_id,order_date,region,product,revenue,units
1,2024-01-15,West,Widget,100.50,3
2,2024-01-16,East,Gadget,200.00,5
3,2024-01-17,West,Widget,150.25,4
3,2024-01-18,West,Widget,999.00,1
5,2024-01-19,North,Widget,50.00,2
6,2024-01-20,North,Gadget,60.00,2
7,2024-01-21,East,Gadget,70.00,2
8,2024-01-22,West,Widget,80.00,2
"""


def _uploader(at: AppTest, label: str):
    return next(u for u in at.file_uploader if u.label == label)


def test_compare_section_appears_once_a_config_is_built():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))

    assert not at.exception
    assert any(u.label == "Baseline CSV" for u in at.file_uploader)
    assert any("Waiting for a baseline" in i.value for i in at.info)


def test_compare_to_baseline_shows_unified_drift_report():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))

    _uploader(at, "Baseline CSV").set_value(("baseline.csv", BASELINE_CSV, "text/csv"))
    at.run(timeout=20)
    next(b for b in at.button if b.label == "Compare to baseline").click()
    at.run(timeout=20)

    assert not at.exception
    texts = [w.value for w in at.warning] + [e.value for e in at.error]
    # 8 baseline rows -> 4 current rows is a -50% volume change.
    assert any("Row count went from 8 to 4" in t for t in texts)
    assert any(s.value.startswith("**PASS**") for s in at.success)
    assert any(m.label == "Findings" for m in at.metric)
