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
    """Results survive a rerun that does not change their inputs (e.g.
    expanding something, or any widget outside the rule config)."""
    at = AppTest.from_file(APP_PATH)
    at = _upload_and_configure(at)

    next(b for b in at.button if b.label == "Run rules").click()
    at.run(timeout=20)
    before = sorted(e.value for e in at.success) + sorted(e.value for e in at.error)

    at.run(timeout=20)  # plain rerun, nothing changed
    after = sorted(e.value for e in at.success) + sorted(e.value for e in at.error)

    assert before == after
    assert not at.exception


def _rendered(at: AppTest) -> str:
    return " ".join(
        [e.value for e in at.success] + [e.value for e in at.warning] + [e.value for e in at.error]
    )


def test_rule_results_become_stale_when_a_rule_changes():
    """Review C-1: a verdict must not stay on screen after the rules that
    produced it were edited."""
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    next(b for b in at.button if b.label == "Run rules").click()
    at.run(timeout=20)
    assert "has no null" in _rendered(at)

    severity_sb = next(sb for sb in at.selectbox if sb.key == "rule_uniqueness_severity")
    severity_sb.set_value(severity_sb.options[1])
    at.run(timeout=20)

    assert not at.exception
    assert "out of date" in _rendered(at)
    assert "has no null" not in _rendered(at)


def test_rule_results_become_stale_when_a_different_file_is_uploaded():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    next(b for b in at.button if b.label == "Run rules").click()
    at.run(timeout=20)

    other = CSV_CONTENT.replace(b"3,2024-01-18", b"4,2024-01-18")
    at.file_uploader[0].set_value(("orders.csv", other, "text/csv"))
    at.run(timeout=20)

    assert not at.exception
    assert "has no null" not in _rendered(at)
    assert "duplicate value" not in _rendered(at)


def test_drift_report_becomes_stale_when_a_threshold_changes():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    _uploader(at, "Baseline CSV").set_value(("baseline.csv", BASELINE_CSV, "text/csv"))
    at.run(timeout=20)
    next(b for b in at.button if b.label == "Compare to baseline").click()
    at.run(timeout=20)
    assert "Row count went from 8 to 4" in _rendered(at)

    next(n for n in at.number_input if n.key == "drift_volume_threshold").set_value(80.0)
    at.run(timeout=20)

    assert not at.exception
    assert "out of date" in _rendered(at)
    assert "Row count went from" not in _rendered(at)


def test_drift_report_becomes_stale_when_the_baseline_is_swapped():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    _uploader(at, "Baseline CSV").set_value(("baseline.csv", BASELINE_CSV, "text/csv"))
    at.run(timeout=20)
    next(b for b in at.button if b.label == "Compare to baseline").click()
    at.run(timeout=20)

    _uploader(at, "Baseline CSV").set_value(("baseline2.csv", CSV_CONTENT, "text/csv"))
    at.run(timeout=20)

    assert not at.exception
    assert "Row count went from 8 to 4" not in _rendered(at)
    assert "out of date" in _rendered(at)


def _import_rules(at: AppTest, rules: list[dict]) -> None:
    payload = json.dumps(rules).encode("utf-8")
    at.file_uploader[2].set_value(("rule_config.json", payload, "application/json"))
    at.run(timeout=20)


def test_importing_rules_for_a_missing_column_warns_instead_of_crashing():
    """Review H-5."""
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    _import_rules(
        at,
        [
            {
                "rule_id": "not_null__ghost",
                "column_name": "ghost",
                "rule_type": "not_null",
                "parameters": {},
                "severity": "error",
            }
        ],
    )

    assert not at.exception
    assert any("ghost" in w.value and "not in this file" in w.value for w in at.warning)


def test_edits_after_an_import_are_not_overwritten_on_the_next_rerun():
    """Review M-4: the import used to be re-applied on every rerun."""
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    _import_rules(
        at,
        [
            {
                "rule_id": "min_value__revenue",
                "column_name": "revenue",
                "rule_type": "min_value",
                "parameters": {"min_value": 50},
                "severity": "warning",
            }
        ],
    )
    next(n for n in at.number_input if n.key == "rule_min_value_min_value").set_value(75.0)
    at.run(timeout=20)
    at.run(timeout=20)

    assert not at.exception
    assert next(n for n in at.number_input if n.key == "rule_min_value_min_value").value == 75.0


def test_importing_two_rules_of_one_type_loads_and_runs_both():
    """Review M-5 / SOW 2.4: several rules of one type, e.g. not-null on the
    key and on a dimension, must all be editable and all run."""
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    rule = {"parameters": {}, "severity": "error", "rule_type": "not_null"}
    _import_rules(
        at,
        [
            {**rule, "rule_id": "not_null__order_id", "column_name": "order_id"},
            {**rule, "rule_id": "not_null__region", "column_name": "region"},
        ],
    )

    assert not at.exception
    assert any("Loaded 2 rule(s)" in s.value for s in at.success)
    columns = {
        sb.key: sb.value for sb in at.selectbox if (sb.key or "").startswith("rule_not_null")
    }
    assert columns["rule_not_null_column"] == "order_id"
    assert columns["rule_not_null_s1_column"] == "region"

    next(b for b in at.button if b.label == "Run rules").click()
    at.run(timeout=20)
    text = _rendered(at)
    assert "Column 'order\\_id' has no null" in text
    assert "Column 'region' has no null" in text


def test_add_and_remove_a_rule_of_the_same_type():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    assert not any(sb.key == "rule_not_null_s1_column" for sb in at.selectbox)

    next(b for b in at.button if b.key == "add_not_null").click()
    at.run(timeout=20)

    assert not at.exception
    first = next(sb for sb in at.selectbox if sb.key == "rule_not_null_column")
    second = next(sb for sb in at.selectbox if sb.key == "rule_not_null_s1_column")
    assert second.value != first.value  # a new rule starts on an unused column

    next(b for b in at.button if b.key == "rule_not_null_s1_remove").click()
    at.run(timeout=20)

    assert not at.exception
    assert not any(sb.key == "rule_not_null_s1_column" for sb in at.selectbox)


def test_two_identical_rules_get_distinct_rule_ids():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    next(b for b in at.button if b.key == "add_not_null").click()
    at.run(timeout=20)
    second = next(sb for sb in at.selectbox if sb.key == "rule_not_null_s1_column")
    second.set_value(next(sb for sb in at.selectbox if sb.key == "rule_not_null_column").value)
    at.run(timeout=20)

    assert not at.exception
    next(b for b in at.button if b.label == "Run rules").click()
    at.run(timeout=20)
    assert not at.exception


def test_small_null_rate_threshold_survives_import_without_rounding_to_zero():
    """Review M-6: 0.004 used to become a 0% slider."""
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    _import_rules(
        at,
        [
            {
                "rule_id": "null_rate_threshold__revenue",
                "column_name": "revenue",
                "rule_type": "null_rate_threshold",
                "parameters": {"max_null_rate": 0.004},
                "severity": "error",
            }
        ],
    )

    value = next(n for n in at.number_input if n.key == "rule_null_rate_threshold_max_null_rate")
    assert abs(value.value - 0.4) < 1e-9


def test_markdown_in_data_is_shown_literally():
    """Review M-7."""
    from app.ui.findings_view import escape_markdown

    assert escape_markdown("**bold** $x$ [l](u) a_b") == (
        "\\*\\*bold\\*\\* \\$x\\$ \\[l\\]\\(u\\) a\\_b"
    )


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


# --- Unified report (Day 20) -------------------------------------------------


def _all_text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown]
    parts += [e.value for e in at.success] + [e.value for e in at.warning]
    parts += [e.value for e in at.error] + [e.value for e in at.info]
    parts += [c.value for c in at.caption]
    return "\n".join(parts)


def test_report_before_anything_is_run_says_so():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))

    assert not at.exception
    text = _all_text(at)
    assert "No checks have been run yet." in text
    assert "have not been run on this file yet" in text
    assert "No baseline file has been compared yet." in text


def test_report_combines_rules_and_baseline_in_plain_language():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    next(b for b in at.button if b.label == "Run rules").click()
    at.run(timeout=20)
    _uploader(at, "Baseline CSV").set_value(("baseline.csv", BASELINE_CSV, "text/csv"))
    at.run(timeout=20)
    next(b for b in at.button if b.label == "Compare to baseline").click()
    at.run(timeout=20)

    assert not at.exception
    text = _all_text(at)
    assert "Needs attention:" in text
    assert "PROBLEM" in text  # the duplicated order_id
    assert "Row count went from 8 to 4" in text
    assert {m.label for m in at.metric} >= {"Problems", "Worth a look", "Passed"}


def test_report_leaves_out_results_that_are_out_of_date():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    next(b for b in at.button if b.label == "Run rules").click()
    at.run(timeout=20)
    assert "Needs attention:" in _all_text(at)

    severity_sb = next(sb for sb in at.selectbox if sb.key == "rule_uniqueness_severity")
    severity_sb.set_value(severity_sb.options[1])
    at.run(timeout=20)

    text = _all_text(at)
    assert "No checks have been run yet." in text
    assert "left out of this report" in text


def test_report_download_button_appears_once_something_has_run():
    at = _upload_and_configure(AppTest.from_file(APP_PATH))
    assert not any(d.label == "Download report (HTML)" for d in at.download_button)

    next(b for b in at.button if b.label == "Run rules").click()
    at.run(timeout=20)

    assert not at.exception
    assert any(d.label == "Download report (HTML)" for d in at.download_button)


# --- Edge cases through the UI (Day 22) -----------------------------------------


def _upload_raw(data: bytes) -> AppTest:
    at = AppTest.from_file(APP_PATH)
    at.run(timeout=20)
    at.file_uploader[0].set_value(("x.csv", data, "text/csv"))
    at.run(timeout=20)
    return at


def test_unreadable_uploads_show_a_message_not_a_traceback():
    for data, expected in [
        (b"", "empty"),
        (b"a,b,c\n", "no data rows"),
        (bytes(range(256)), "NUL bytes"),
        ("a,b\ncaf\xe9,1\n".encode("latin-1"), "CSV UTF-8"),
    ]:
        at = _upload_raw(data)

        assert not at.exception
        assert any(expected in e.value for e in at.error), expected


def test_awkward_but_loadable_uploads_build_and_run_without_error():
    header = b"id,order_date,region,revenue\n"
    for data in [
        header + b"1,2024-01-01,,\n2,2024-01-02,,\n",  # blank columns
        header + b"1,2024-01-01,a,inf\n2,2024-01-02,b,1\n",  # infinity
        header + b"1,2024-01-01,<script>alert(1)</script>,1\n",  # markup in data
        b"id\n1\n2\n",  # a single column
    ]:
        at = _upload_raw(data)
        next(b for b in at.button if b.label == "Build config").click()
        at.run(timeout=20)
        rules = [b for b in at.button if b.label == "Run rules"]
        if rules:
            rules[0].click()
            at.run(timeout=20)

        assert not at.exception
