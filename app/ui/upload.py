"""Streamlit page: upload a CSV, preview its inferred schema, configure
which columns play which role (primary key / date / dimensions / metrics),
profile the dataset, and run configurable data quality rules against it.

This module is a thin presentation layer. All parsing, validation, and
business logic live in app.core — see docs/adr/0001 for why.
"""

import io
from collections.abc import Callable

import duckdb
import pandas as pd
import streamlit as st
from pydantic import ValidationError

from app.core.config import (
    ConfigError,
    DatasetProject,
    create_dataset_project,
    validate_against_schema,
)
from app.core.ingestion import IngestionError, load_csv, schema_to_dataframe
from app.core.profiler import profile_dataset
from app.core.report import RULE_TYPE_LABELS, build_report
from app.core.rules.engine import RuleEngineError, evaluate_rules
from app.core.rules.schema import (
    EXPECTED_DATA_TYPES,
    RuleConfigError,
    RuleDefinition,
    RuleSeverity,
    RuleType,
    rules_from_json,
    rules_to_json,
)
from app.ui import run_state
from app.ui.compare import DRIFT_FINDINGS_KEY, render_compare_to_baseline
from app.ui.findings_view import escape_markdown, render_finding
from app.ui.report import render_report

st.set_page_config(page_title="FilePulse — Upload", page_icon="📤", layout="wide")


# --- Rule configuration UI: labels, defaults, and per-type widgets --------
#
# One small piece per RuleType, dispatched by dict lookup rather than
# if/elif branching on rule_type — the same pattern used throughout
# app/core (profiler.py's SQL builders, schema.py's parameter validators,
# engine.py's SQL builders and interpreters), now extended to the UI layer.


# Rule types that default to "enabled" when no imported config says
# otherwise — chosen because they have a universally reasonable default
# (e.g. a primary key should be unique) rather than needing a
# dataset-specific threshold the user must actually decide (min_value,
# null_rate_threshold default OFF for that reason).
_DEFAULT_ENABLED_RULE_TYPES = frozenset(
    {
        RuleType.UNIQUENESS,
        RuleType.NOT_NULL,
        RuleType.MAX_DATE_AGE,
        RuleType.COLUMN_PRESENCE,
        RuleType.EXPECTED_DATA_TYPE,
        RuleType.ROW_COUNT_RANGE,
    }
)


@st.cache_data(show_spinner=False, max_entries=8)
def _cached_load(data: bytes):
    """Parse once per distinct file content, not on every widget click (M-9)."""
    return load_csv(io.BytesIO(data))


@st.cache_data(show_spinner=False, max_entries=8)
def _cached_profile(data: bytes, project_json: str):
    df, _ = _cached_load(data)
    return profile_dataset(df, DatasetProject.from_json(project_json))


RULE_RESULTS_KEY = "rule_results"


def _clear_results_for_rules() -> None:
    run_state.clear(RULE_RESULTS_KEY)


def _clear_results() -> None:
    """Drop every stored run (rules and drift): they belong to a specific
    file + config, and either changing invalidates them."""
    run_state.clear(RULE_RESULTS_KEY)
    run_state.clear(DRIFT_FINDINGS_KEY)


def _default_column_for_rule_type(rule_type: RuleType, project: DatasetProject) -> str | None:
    """A sensible starting column for each column-scoped rule type, based
    on the roles already chosen in the dataset project. Returns None for
    the one dataset-level rule type (row_count_range) and for min_value
    when there's no metric column to suggest.
    """
    if rule_type in (
        RuleType.UNIQUENESS,
        RuleType.NOT_NULL,
        RuleType.COLUMN_PRESENCE,
        RuleType.EXPECTED_DATA_TYPE,
    ):
        return project.primary_key
    if rule_type == RuleType.MAX_DATE_AGE:
        return project.date_column
    if rule_type == RuleType.NULL_RATE_THRESHOLD:
        return project.dimension_columns[0] if project.dimension_columns else project.date_column
    if rule_type == RuleType.MIN_VALUE:
        return project.metric_columns[0] if project.metric_columns else None
    return None  # row_count_range: dataset-level, no column


def _seed(key: str, value: object, force: bool) -> None:
    """Put `value` in session_state: always when `force` (an import just
    happened), otherwise only if the widget has no value yet. Never
    overwriting on ordinary reruns is what lets the user's own edits stick
    (review finding M-4)."""
    if force:
        st.session_state[key] = value
    else:
        st.session_state.setdefault(key, value)


def _params_none(key_prefix: str, defaults: dict, force: bool) -> dict:
    return {}


def _params_min_value(key_prefix: str, defaults: dict, force: bool) -> dict:
    state_key = f"{key_prefix}_min_value"
    _seed(state_key, float(defaults.get("min_value", 0.0)), force)
    value = st.number_input("Minimum value", key=state_key)
    return {"min_value": value}


def _params_max_date_age(key_prefix: str, defaults: dict, force: bool) -> dict:
    state_key = f"{key_prefix}_max_age_days"
    _seed(state_key, int(defaults.get("max_age_days", 30)), force)
    value = st.number_input("Max age (days)", min_value=1, key=state_key)
    return {"max_age_days": value}


def _params_null_rate_threshold(key_prefix: str, defaults: dict, force: bool) -> dict:
    state_key = f"{key_prefix}_max_null_rate"
    # A float percentage, not an integer slider: an imported 0.004 (0.4%) used
    # to be rounded to 0% and silently became a "no nulls at all" rule (M-6).
    _seed(state_key, float(defaults.get("max_null_rate", 0.10)) * 100, force)
    pct = st.number_input(
        "Max null rate (%)", min_value=0.0, max_value=100.0, step=0.1, format="%.2f", key=state_key
    )
    return {"max_null_rate": pct / 100}


def _params_expected_data_type(key_prefix: str, defaults: dict, force: bool) -> dict:
    options = list(EXPECTED_DATA_TYPES)
    state_key = f"{key_prefix}_expected_type"
    initial = defaults.get("expected_type")
    _seed(state_key, initial if initial in options else options[0], force)
    value = st.selectbox("Expected type", options=options, key=state_key)
    return {"expected_type": value}


def _params_row_count_range(key_prefix: str, defaults: dict, force: bool) -> dict:
    col_a, col_b = st.columns(2)

    min_key = f"{key_prefix}_min_rows"
    _seed(min_key, int(defaults.get("min_rows", 1)), force)
    min_rows = col_a.number_input("Min rows", min_value=0, key=min_key)

    max_enabled_key = f"{key_prefix}_max_rows_enabled"
    _seed(max_enabled_key, "max_rows" in defaults, force)
    set_max = col_b.checkbox("Set max rows", key=max_enabled_key)

    parameters: dict = {"min_rows": int(min_rows)}
    if set_max:
        max_key = f"{key_prefix}_max_rows"
        _seed(max_key, int(defaults.get("max_rows", 1000)), force)
        parameters["max_rows"] = int(col_b.number_input("Max rows", min_value=0, key=max_key))
    return parameters


_RULE_PARAM_WIDGETS: dict[RuleType, Callable[[str, dict, bool], dict]] = {
    RuleType.UNIQUENESS: _params_none,
    RuleType.NOT_NULL: _params_none,
    RuleType.MIN_VALUE: _params_min_value,
    RuleType.MAX_DATE_AGE: _params_max_date_age,
    RuleType.NULL_RATE_THRESHOLD: _params_null_rate_threshold,
    RuleType.COLUMN_PRESENCE: _params_none,
    RuleType.EXPECTED_DATA_TYPE: _params_expected_data_type,
    RuleType.ROW_COUNT_RANGE: _params_row_count_range,
}


# --- Seeding widget state from an imported config -------------------------
#
# A keyed Streamlit widget only honors its `value=`/`index=` argument the
# *first* time that key is created; on every later rerun it falls back to
# whatever's already in st.session_state for that key, ignoring the
# argument entirely. That means simply recomputing "the right default" in
# Python isn't enough once the rule widgets have already been rendered at
# least once in a session (the normal case — a user sees the rule
# checklist, *then* decides to import a previously saved configuration).
# Making an import actually take visible effect means writing straight
# into st.session_state for each affected key, before those widgets are
# (re-)created further down.
#
# The per-rule-type parameter widgets (_params_min_value and friends,
# above) already do this themselves for their own keys, based on whatever
# `defaults` dict they're called with — so only the three fields common to
# every rule type (enabled / column / severity), set directly in the main
# loop below rather than by a per-type function, need seeding here.


def _usable_imported_rules(
    imported_rules: list[RuleDefinition], column_names: list[str]
) -> tuple[dict[RuleType, list[RuleDefinition]], list[str]]:
    """Group imported rules by type, and say what was left out.

    Returns (rules by type, warnings). Rules naming a column that is not in
    this file are skipped with a warning (H-5: seeding a selectbox with a
    value that is not among its options silently re-points the rule).
    """
    usable: dict[RuleType, list[RuleDefinition]] = {}
    warnings: list[str] = []
    for rule in imported_rules:
        if rule.column_name is not None and rule.column_name not in column_names:
            warnings.append(
                f"Skipped {RULE_TYPE_LABELS[rule.rule_type]} rule for column "
                f"'{rule.column_name}': that column is not in this file."
            )
        else:
            usable.setdefault(rule.rule_type, []).append(rule)
    return usable, warnings


# --- Several rules of one type ("slots") ------------------------------------
#
# Each rule type has a list of slots; each slot is one rule with its own
# widgets. Slot 0 keeps the original widget keys (`rule_<type>_...`) so
# existing keys and saved sessions keep working; later slots use
# `rule_<type>_s<n>_...`. Slot numbers only ever grow, so a removed slot's
# leftover widget state is never picked up by a later one.


def _slots_key(rule_type: RuleType) -> str:
    return f"rule_slots_{rule_type.value}"


def _next_slot_key(rule_type: RuleType) -> str:
    return f"rule_next_slot_{rule_type.value}"


def _slot_prefix(rule_type: RuleType, slot: int) -> str:
    base = f"rule_{rule_type.value}"
    return base if slot == 0 else f"{base}_s{slot}"


def _slots(rule_type: RuleType) -> list[int]:
    st.session_state.setdefault(_slots_key(rule_type), [0])
    st.session_state.setdefault(_next_slot_key(rule_type), 1)
    return st.session_state[_slots_key(rule_type)]


def _add_slot(rule_type: RuleType, column_names: list[str]) -> None:
    slots = _slots(rule_type)
    slot = st.session_state[_next_slot_key(rule_type)]
    st.session_state[_next_slot_key(rule_type)] = slot + 1
    prefix = _slot_prefix(rule_type, slot)
    used = {st.session_state.get(f"{_slot_prefix(rule_type, s)}_column") for s in slots}
    unused = [c for c in column_names if c not in used]
    st.session_state[f"{prefix}_enabled"] = True
    st.session_state[f"{prefix}_column"] = (unused or column_names)[0]
    slots.append(slot)


def _remove_slot(rule_type: RuleType, slot: int) -> None:
    st.session_state[_slots_key(rule_type)] = [s for s in _slots(rule_type) if s != slot]


def _seed_rule_widget_state_from_import(
    imported_by_type: dict[RuleType, list[RuleDefinition]],
) -> None:
    """Write imported rule values directly into session_state so they take
    effect even if the rule widgets already exist from an earlier render.
    Called once per distinct imported file (M-4), never on later reruns.
    """
    for rule_type in RuleType:
        rules = imported_by_type.get(rule_type, [])
        if not rules:
            st.session_state[_slots_key(rule_type)] = [0]
            st.session_state[_next_slot_key(rule_type)] = 1
            st.session_state[f"{_slot_prefix(rule_type, 0)}_enabled"] = False
            continue

        st.session_state[_slots_key(rule_type)] = list(range(len(rules)))
        st.session_state[_next_slot_key(rule_type)] = len(rules)
        for slot, rule in enumerate(rules):
            key_prefix = _slot_prefix(rule_type, slot)
            st.session_state[f"{key_prefix}_enabled"] = True
            if rule.column_name is not None:
                st.session_state[f"{key_prefix}_column"] = rule.column_name
            st.session_state[f"{key_prefix}_severity"] = rule.severity


st.title("Upload a CSV")
st.write("Upload a CSV file to see a preview of its data and its inferred column schema.")

uploaded_file = st.file_uploader("Choose a CSV file", type=["csv"])

if uploaded_file is None:
    st.info("Waiting for a file to be uploaded.")
else:
    file_bytes = uploaded_file.getvalue()
    file_digest = run_state.digest(file_bytes)
    try:
        df, schema = _cached_load(file_bytes)
    except IngestionError as exc:
        st.error(f"Could not load **{escape_markdown(uploaded_file.name)}**: {exc}")
    else:
        st.success(
            f"Loaded **{escape_markdown(uploaded_file.name)}** — "
            f"{df.shape[0]} rows × {df.shape[1]} columns."
        )

        st.subheader("Inferred schema")
        st.dataframe(schema_to_dataframe(schema), width="stretch", hide_index=True)

        st.subheader("Preview")
        st.dataframe(df.head(20), width="stretch")

        # --- Column configuration -------------------------------------
        st.divider()
        st.subheader("Configure dataset project")
        st.write(
            "Tell FilePulse which column is the primary key, which is the "
            "date column, and which columns are dimensions vs. metrics."
        )

        column_names = list(df.columns)

        # An imported config pre-fills the widgets below. If it references
        # columns that no longer exist in this file, we warn and fall back
        # to blank/default selections rather than crashing.
        imported_project: DatasetProject | None = None
        config_file = st.file_uploader(
            "Import a saved config (JSON) — optional",
            type=["json"],
            key="config_upload",
        )
        if config_file is not None:
            try:
                imported_project = DatasetProject.from_json(config_file.getvalue().decode("utf-8"))
                validate_against_schema(imported_project, column_names)
                st.success(f"Loaded config **{escape_markdown(imported_project.name)}**.")
            except (ConfigError, UnicodeDecodeError) as exc:
                st.warning(f"Could not apply imported config to this file: {exc}")
                imported_project = None

        def _default_index(options: list[str], value: str | None) -> int:
            return options.index(value) if value in options else 0

        def _default_multiselect(options: list[str], values: tuple[str, ...]) -> list[str]:
            return [v for v in values if v in options]

        default_name = imported_project.name if imported_project else "My Dataset Project"
        default_primary_key = imported_project.primary_key if imported_project else None
        # Without an import, suggest the first column that really holds dates
        # (rather than whatever column comes first, which was often an ID).
        first_date_column = next((c.name for c in schema if c.inferred_type == "date"), None)
        default_date_column = (
            imported_project.date_column if imported_project else first_date_column
        )
        default_dimensions = imported_project.dimension_columns if imported_project else ()
        default_metrics = imported_project.metric_columns if imported_project else ()

        name = st.text_input("Project name", value=default_name)
        primary_key = st.selectbox(
            "Primary key column",
            options=column_names,
            index=_default_index(column_names, default_primary_key),
        )
        date_column = st.selectbox(
            "Date column",
            options=column_names,
            index=_default_index(column_names, default_date_column),
        )
        _date_type = next((c.inferred_type for c in schema if c.name == date_column), None)
        if _date_type != "date":
            st.caption(
                f"⚠️ FilePulse reads '{escape_markdown(date_column)}' as {_date_type}, not as dates, "
                "so date checks (latest date, date range) will not be meaningful. "
                "Pick a column that holds dates if the file has one."
            )
        dimension_columns = st.multiselect(
            "Dimension columns",
            options=column_names,
            default=_default_multiselect(column_names, default_dimensions),
        )
        metric_columns = st.multiselect(
            "Metric columns",
            options=column_names,
            default=_default_multiselect(column_names, default_metrics),
        )

        if st.button("Build config", type="primary"):
            try:
                project = create_dataset_project(
                    name=name,
                    primary_key=primary_key,
                    date_column=date_column,
                    dimension_columns=dimension_columns,
                    metric_columns=metric_columns,
                    available_columns=column_names,
                )
            except ConfigError as exc:
                st.error(f"Invalid configuration: {exc}")
                st.session_state.pop("dataset_project", None)
                _clear_results()
            else:
                st.session_state["dataset_project"] = project
                # A freshly (re)built config invalidates any earlier rule run.
                _clear_results()

        # Everything below reads the config back out of session_state rather
        # than staying nested inside the "Build config" button's own
        # if-block. st.button() only returns True for the single rerun
        # immediately after its own click — later interactions further down
        # the page (like clicking "Run rules") trigger their own reruns, on
        # which "Build config" has already reverted to False. Nesting
        # everything inside that one-shot block would make the whole
        # profiler + rules section vanish the moment any other widget on
        # the page is touched.
        project = st.session_state.get("dataset_project")
        if project is not None:
            try:
                validate_against_schema(project, column_names)
            except ConfigError:
                # Stale — doesn't match the currently uploaded file (e.g. a
                # different CSV was uploaded in the meantime). Drop it
                # rather than show a mismatched config.
                st.session_state.pop("dataset_project", None)
                _clear_results()
                project = None

        if project is not None:
            st.success(f"Configuration **{escape_markdown(project.name)}** is valid.")
            with st.expander("View configuration"):
                st.json(project.to_dict())
            st.download_button(
                "Download config as JSON",
                data=project.to_json(),
                file_name=f"{project.name.strip().replace(' ', '_').lower()}_config.json",
                mime="application/json",
                key="download_dataset_config",
            )

            # The combined report is the primary screen, so it sits first;
            # it is filled in at the end of the script, once the rule and
            # drift results for this run are known.
            st.divider()
            report_slot = st.container()
            profile_summary = None

            # --- Profiler report ---------------------------------
            st.divider()
            st.subheader("Profiler report")

            try:
                report = _cached_profile(file_bytes, project.to_json())
            except ConfigError as exc:
                st.error(f"Could not profile this dataset: {exc}")
            else:
                profile_summary = report
                overview_col1, overview_col2 = st.columns(2)
                overview_col1.metric("Rows", f"{report.row_count:,}")
                overview_col2.metric("Columns", report.column_count)

                st.markdown("**Column summary**")
                column_rows = [
                    {
                        "column": c.name,
                        "null_count": c.null_count,
                        "null_rate": f"{c.null_rate:.1%}",
                        "distinct_count": c.distinct_count,
                    }
                    for c in report.columns
                ]
                st.dataframe(pd.DataFrame(column_rows), width="stretch", hide_index=True)

                if report.metric_summaries:
                    st.markdown("**Metric summary**")
                    metric_rows = [
                        {
                            "metric": m.name,
                            "mean": m.mean,
                            "std": m.std,
                            "min": m.min,
                            "max": m.max,
                        }
                        for m in report.metric_summaries
                    ]
                    st.dataframe(pd.DataFrame(metric_rows), width="stretch", hide_index=True)

                st.markdown("**Primary key duplicates**")
                dup_col1, dup_col2 = st.columns(2)
                dup_col1.metric("Duplicated key values", report.primary_key_duplicate_group_count)
                dup_col2.metric("Rows involved", report.primary_key_duplicate_row_count)

                st.markdown("**Date range**")
                date_col1, date_col2, date_col3 = st.columns(3)
                date_col1.metric("Min date", report.date_min or "—")
                date_col2.metric("Max date", report.date_max or "—")
                date_col3.metric("Unparseable dates", report.date_unparseable_count)

                with st.expander("View SQL used"):
                    for label, sql in report.sql_statements.items():
                        st.caption(label)
                        st.code(sql, language="sql")

            # --- Data quality rules -------------------------------
            st.divider()
            st.subheader("Data quality rules")
            st.write(
                "Enable the checks you want, adjust their thresholds, then run "
                "them against this file. Every rule can be turned off — nothing "
                "here requires touching code."
            )

            imported_by_type: dict[RuleType, list[RuleDefinition]] = {}
            just_imported = False
            rules_config_file = st.file_uploader(
                "Import a saved rule configuration (JSON) — optional",
                type=["json"],
                key="rules_config_upload",
            )
            if rules_config_file is not None:
                import_bytes = rules_config_file.getvalue()
                import_digest = run_state.digest(import_bytes, ",".join(column_names))
                try:
                    imported_rules = rules_from_json(import_bytes.decode("utf-8"))
                except (RuleConfigError, ValidationError, UnicodeDecodeError, ValueError) as exc:
                    st.warning(f"Could not load the imported rule configuration: {exc}")
                else:
                    imported_by_type, import_warnings = _usable_imported_rules(
                        imported_rules, column_names
                    )
                    st.success(
                        f"Loaded {sum(len(v) for v in imported_by_type.values())} rule(s) "
                        "from the imported configuration."
                    )
                    for warning in import_warnings:
                        st.warning(escape_markdown(warning))
                    # Seed the widgets once per imported file: re-seeding on
                    # every rerun wiped the user's edits as soon as they
                    # touched anything (M-4).
                    just_imported = st.session_state.get("rules_import_digest") != import_digest
                    if just_imported:
                        _seed_rule_widget_state_from_import(imported_by_type)
                        st.session_state["rules_import_digest"] = import_digest
                        _clear_results_for_rules()
            else:
                st.session_state.pop("rules_import_digest", None)
                just_imported = False
            schema_by_name = {s.name: s.inferred_type for s in schema}

            active_rules: list[RuleDefinition] = []
            rule_errors: list[str] = []

            used_rule_ids: dict[str, int] = {}

            for rule_type in RuleType:
                label = RULE_TYPE_LABELS[rule_type]
                is_dataset_level = rule_type == RuleType.ROW_COUNT_RANGE
                default_column = _default_column_for_rule_type(rule_type, project)
                imported_for_type = imported_by_type.get(rule_type, [])

                with st.expander(label, expanded=False):
                    slots = list(_slots(rule_type))
                    for position, slot in enumerate(slots):
                        key_prefix = _slot_prefix(rule_type, slot)
                        imported_rule = (
                            imported_for_type[slot] if slot < len(imported_for_type) else None
                        )
                        if len(slots) > 1:
                            st.markdown(f"**{label} rule {position + 1}**")

                        # Only a truly first-ever render gets a default;
                        # setdefault is a no-op once the user (or an import)
                        # has set the value, which also avoids passing a
                        # `value=`/`index=` to an already-keyed widget.
                        default_enabled = rule_type in _DEFAULT_ENABLED_RULE_TYPES and (
                            is_dataset_level or default_column is not None
                        )
                        if rule_type == RuleType.MAX_DATE_AGE:
                            # A freshness check on a column that is not dates
                            # can only fail with "no valid dates".
                            default_enabled = default_enabled and (
                                schema_by_name.get(default_column) == "date"
                            )
                        st.session_state.setdefault(f"{key_prefix}_enabled", default_enabled)
                        enabled = st.checkbox("Enabled", key=f"{key_prefix}_enabled")

                        column_name = None
                        if not is_dataset_level:
                            st.session_state.setdefault(
                                f"{key_prefix}_column", default_column or column_names[0]
                            )
                            column_name = st.selectbox(
                                "Column", options=column_names, key=f"{key_prefix}_column"
                            )

                        # Imported parameters are forced into the widgets only
                        # on the run that performed the import (M-4).
                        force = just_imported and imported_rule is not None
                        param_defaults = dict(imported_rule.parameters) if imported_rule else {}
                        if (
                            not imported_rule
                            and rule_type == RuleType.EXPECTED_DATA_TYPE
                            and column_name in schema_by_name
                        ):
                            param_defaults = {"expected_type": schema_by_name[column_name]}
                        parameters = _RULE_PARAM_WIDGETS[rule_type](
                            key_prefix, param_defaults, force
                        )

                        st.session_state.setdefault(f"{key_prefix}_severity", RuleSeverity.ERROR)
                        severity = st.selectbox(
                            "Severity",
                            options=list(RuleSeverity),
                            format_func=lambda s: s.value,
                            key=f"{key_prefix}_severity",
                        )

                        if len(slots) > 1:
                            # on_click callbacks run before the next script
                            # run, so no st.rerun() is needed (and behaviour
                            # does not depend on the Streamlit version).
                            st.button(
                                "Remove this rule",
                                key=f"{key_prefix}_remove",
                                on_click=_remove_slot,
                                args=(rule_type, slot),
                            )

                        if enabled:
                            base_id = f"{rule_type.value}__{column_name or 'dataset'}"
                            used_rule_ids[base_id] = used_rule_ids.get(base_id, 0) + 1
                            rule_id = (
                                base_id
                                if used_rule_ids[base_id] == 1
                                else f"{base_id}__{used_rule_ids[base_id]}"
                            )
                            try:
                                active_rules.append(
                                    RuleDefinition(
                                        rule_id=rule_id,
                                        column_name=column_name,
                                        rule_type=rule_type,
                                        parameters=parameters,
                                        severity=severity,
                                    )
                                )
                            except ValidationError as exc:
                                rule_errors.append(f"**{label}**: {exc}")

                        if len(slots) > 1 and position < len(slots) - 1:
                            st.divider()

                    st.button(
                        f"Add another {label.lower()} rule",
                        key=f"add_{rule_type.value}",
                        on_click=_add_slot,
                        args=(rule_type, column_names),
                    )

            for err in rule_errors:
                st.error(err)

            st.download_button(
                "Download rule configuration as JSON",
                data=rules_to_json(active_rules),
                file_name="rule_config.json",
                mime="application/json",
                disabled=not active_rules,
                key="download_rule_config",
            )

            # A run is valid only for the exact file + config + rules it was
            # computed from (C-1).
            rules_fingerprint = run_state.digest(
                file_digest, project.to_json(), rules_to_json(active_rules) if active_rules else ""
            )
            if st.button("Run rules", type="primary", disabled=not active_rules):
                rules_con = duckdb.connect()
                try:
                    try:
                        run_state.store(
                            RULE_RESULTS_KEY,
                            rules_fingerprint,
                            evaluate_rules(df, rules_con, active_rules),
                        )
                    except (RuleEngineError, duckdb.Error, ValueError, TypeError) as exc:
                        run_state.clear(RULE_RESULTS_KEY)
                        st.error(f"Could not evaluate rules: {escape_markdown(str(exc))}")
                finally:
                    rules_con.close()

            stored_results, results_stale = run_state.fetch(RULE_RESULTS_KEY, rules_fingerprint)
            if results_stale:
                st.warning(
                    "The rule results below are out of date - the file, configuration or "
                    "rules changed since they were run. Click **Run rules** to refresh."
                )
            if stored_results:
                with st.expander("Detailed rule results (technical view)"):
                    for result in stored_results:
                        extra = []
                        if result.offending_row_count is not None:
                            extra.append(f"{result.offending_row_count} offending row(s)")
                        render_finding(result, extra_details=extra)

            st.divider()
            drift_findings, drift_stale = render_compare_to_baseline(df, project, file_digest)

            stale_notes = []
            if results_stale:
                stale_notes.append(
                    "The rule results are out of date, so they are left out of this report. "
                    "Run the rules again to include them."
                )
            if drift_stale:
                stale_notes.append(
                    "The baseline comparison is out of date, so it is left out of this report. "
                    "Compare to the baseline again to include it."
                )
            with report_slot:
                render_report(
                    build_report(project.name, profile_summary, stored_results, drift_findings),
                    stale_notes=stale_notes,
                )
