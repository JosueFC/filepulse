"""Streamlit page: upload a CSV, preview its inferred schema, configure
which columns play which role (primary key / date / dimensions / metrics),
profile the dataset, and run configurable data quality rules against it.

This module is a thin presentation layer. All parsing, validation, and
business logic live in app.core — see docs/adr/0001 for why.
"""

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
from app.core.rules.engine import RuleEngineError, evaluate_rules
from app.core.rules.result import RuleStatus
from app.core.rules.schema import (
    EXPECTED_DATA_TYPES,
    RuleConfigError,
    RuleDefinition,
    RuleSeverity,
    RuleType,
    rules_from_json,
    rules_to_json,
)

st.set_page_config(page_title="FilePulse — Upload", page_icon="📤", layout="wide")


# --- Rule configuration UI: labels, defaults, and per-type widgets --------
#
# One small piece per RuleType, dispatched by dict lookup rather than
# if/elif branching on rule_type — the same pattern used throughout
# app/core (profiler.py's SQL builders, schema.py's parameter validators,
# engine.py's SQL builders and interpreters), now extended to the UI layer.

RULE_TYPE_LABELS: dict[RuleType, str] = {
    RuleType.UNIQUENESS: "Uniqueness",
    RuleType.NOT_NULL: "Not null",
    RuleType.MIN_VALUE: "Minimum value",
    RuleType.MAX_DATE_AGE: "Maximum date age",
    RuleType.NULL_RATE_THRESHOLD: "Null rate threshold",
    RuleType.COLUMN_PRESENCE: "Column presence",
    RuleType.EXPECTED_DATA_TYPE: "Expected data type",
    RuleType.ROW_COUNT_RANGE: "Row count range",
}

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

_STATUS_RENDERERS = {
    RuleStatus.PASS: st.success,
    RuleStatus.WARNING: st.warning,
    RuleStatus.FAIL: st.error,
}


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


def _params_none(key_prefix: str, defaults: dict) -> dict:
    return {}


def _params_min_value(key_prefix: str, defaults: dict) -> dict:
    state_key = f"{key_prefix}_min_value"
    if "min_value" in defaults:
        st.session_state[state_key] = float(defaults["min_value"])
    else:
        st.session_state.setdefault(state_key, 0.0)
    value = st.number_input("Minimum value", key=state_key)
    return {"min_value": value}


def _params_max_date_age(key_prefix: str, defaults: dict) -> dict:
    state_key = f"{key_prefix}_max_age_days"
    if "max_age_days" in defaults:
        st.session_state[state_key] = int(defaults["max_age_days"])
    else:
        st.session_state.setdefault(state_key, 30)
    value = st.number_input("Max age (days)", min_value=1, key=state_key)
    return {"max_age_days": value}


def _params_null_rate_threshold(key_prefix: str, defaults: dict) -> dict:
    state_key = f"{key_prefix}_max_null_rate"
    if "max_null_rate" in defaults:
        st.session_state[state_key] = int(round(float(defaults["max_null_rate"]) * 100))
    else:
        st.session_state.setdefault(state_key, 10)
    pct = st.slider("Max null rate (%)", 0, 100, key=state_key)
    return {"max_null_rate": pct / 100}


def _params_expected_data_type(key_prefix: str, defaults: dict) -> dict:
    options = list(EXPECTED_DATA_TYPES)
    state_key = f"{key_prefix}_expected_type"
    if defaults.get("expected_type") in options:
        st.session_state[state_key] = defaults["expected_type"]
    else:
        st.session_state.setdefault(state_key, options[0])
    value = st.selectbox("Expected type", options=options, key=state_key)
    return {"expected_type": value}


def _params_row_count_range(key_prefix: str, defaults: dict) -> dict:
    col_a, col_b = st.columns(2)

    min_key = f"{key_prefix}_min_rows"
    if "min_rows" in defaults:
        st.session_state[min_key] = int(defaults["min_rows"])
    else:
        st.session_state.setdefault(min_key, 1)
    min_rows = col_a.number_input("Min rows", min_value=0, key=min_key)

    max_enabled_key = f"{key_prefix}_max_rows_enabled"
    st.session_state.setdefault(max_enabled_key, "max_rows" in defaults)
    if "max_rows" in defaults:
        st.session_state[max_enabled_key] = True
    set_max = col_b.checkbox("Set max rows", key=max_enabled_key)

    parameters: dict = {"min_rows": int(min_rows)}
    if set_max:
        max_key = f"{key_prefix}_max_rows"
        if "max_rows" in defaults:
            st.session_state[max_key] = int(defaults["max_rows"])
        else:
            st.session_state.setdefault(max_key, 1000)
        parameters["max_rows"] = int(col_b.number_input("Max rows", min_value=0, key=max_key))
    return parameters


_RULE_PARAM_WIDGETS: dict[RuleType, Callable[[str, dict], dict]] = {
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


def _seed_rule_widget_state_from_import(imported_rules: list[RuleDefinition]) -> None:
    """Write imported rule values directly into session_state so they take
    effect even if the rule widgets already exist from an earlier render.
    """
    imported_by_type = {r.rule_type: r for r in imported_rules}
    for rule_type in RuleType:
        key_prefix = f"rule_{rule_type.value}"
        imported_rule = imported_by_type.get(rule_type)

        st.session_state[f"{key_prefix}_enabled"] = imported_rule is not None
        if imported_rule is None:
            continue

        if imported_rule.column_name is not None:
            st.session_state[f"{key_prefix}_column"] = imported_rule.column_name
        st.session_state[f"{key_prefix}_severity"] = imported_rule.severity


st.title("Upload a CSV")
st.write("Upload a CSV file to see a preview of its data and its inferred column schema.")

uploaded_file = st.file_uploader("Choose a CSV file", type=["csv"])

if uploaded_file is None:
    st.info("Waiting for a file to be uploaded.")
else:
    try:
        df, schema = load_csv(uploaded_file)
    except IngestionError as exc:
        st.error(f"Could not load **{uploaded_file.name}**: {exc}")
    else:
        st.success(f"Loaded **{uploaded_file.name}** — {df.shape[0]} rows × {df.shape[1]} columns.")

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
                st.success(f"Loaded config **{imported_project.name}**.")
            except (ConfigError, UnicodeDecodeError) as exc:
                st.warning(f"Could not apply imported config to this file: {exc}")
                imported_project = None

        def _default_index(options: list[str], value: str | None) -> int:
            return options.index(value) if value in options else 0

        def _default_multiselect(options: list[str], values: tuple[str, ...]) -> list[str]:
            return [v for v in values if v in options]

        default_name = imported_project.name if imported_project else "My Dataset Project"
        default_primary_key = imported_project.primary_key if imported_project else None
        default_date_column = imported_project.date_column if imported_project else None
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
                st.session_state.pop("rule_results", None)
            else:
                st.session_state["dataset_project"] = project
                # A freshly (re)built config invalidates any earlier rule run.
                st.session_state.pop("rule_results", None)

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
                st.session_state.pop("rule_results", None)
                project = None

        if project is not None:
            st.success(f"Configuration **{project.name}** is valid.")
            st.json(project.to_dict())
            st.download_button(
                "Download config as JSON",
                data=project.to_json(),
                file_name=f"{project.name.strip().replace(' ', '_').lower()}_config.json",
                mime="application/json",
                key="download_dataset_config",
            )

            # --- Profiler report ---------------------------------
            st.divider()
            st.subheader("Profiler report")

            try:
                report = profile_dataset(df, project)
            except ConfigError as exc:
                st.error(f"Could not profile this dataset: {exc}")
            else:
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

            imported_rules: list[RuleDefinition] | None = None
            rules_config_file = st.file_uploader(
                "Import a saved rule configuration (JSON) — optional",
                type=["json"],
                key="rules_config_upload",
            )
            if rules_config_file is not None:
                try:
                    imported_rules = rules_from_json(rules_config_file.getvalue().decode("utf-8"))
                    _seed_rule_widget_state_from_import(imported_rules)
                    st.success(
                        f"Loaded {len(imported_rules)} rule(s) from the imported configuration."
                    )
                except (RuleConfigError, ValidationError, UnicodeDecodeError) as exc:
                    st.warning(f"Could not load the imported rule configuration: {exc}")
                    imported_rules = None

            imported_by_type: dict[RuleType, RuleDefinition] = (
                {r.rule_type: r for r in imported_rules} if imported_rules else {}
            )
            schema_by_name = {s.name: s.inferred_type for s in schema}

            active_rules: list[RuleDefinition] = []
            rule_errors: list[str] = []

            for rule_type in RuleType:
                imported_rule = imported_by_type.get(rule_type)
                label = RULE_TYPE_LABELS[rule_type]
                key_prefix = f"rule_{rule_type.value}"
                is_dataset_level = rule_type == RuleType.ROW_COUNT_RANGE
                default_column = _default_column_for_rule_type(rule_type, project)

                # _seed_rule_widget_state_from_import() has already written
                # the imported enabled/column/severity values into
                # session_state, if an import happened. setdefault() here
                # only fills in a value on a truly first-ever render (no
                # import, widget key not seen before this session) — it's a
                # no-op whenever something's already been seeded or the
                # user has interacted with the widget, which is exactly
                # what avoids simultaneously passing a `value=`/`index=`
                # argument to an already-keyed widget (Streamlit warns
                # against that combination).
                default_enabled = rule_type in _DEFAULT_ENABLED_RULE_TYPES and (
                    is_dataset_level or default_column is not None
                )
                st.session_state.setdefault(f"{key_prefix}_enabled", default_enabled)

                with st.expander(label, expanded=False):
                    enabled = st.checkbox("Enabled", key=f"{key_prefix}_enabled")

                    column_name = None
                    if not is_dataset_level:
                        st.session_state.setdefault(
                            f"{key_prefix}_column", default_column or column_names[0]
                        )
                        column_name = st.selectbox(
                            "Column", options=column_names, key=f"{key_prefix}_column"
                        )

                    param_defaults = dict(imported_rule.parameters) if imported_rule else {}
                    if (
                        not imported_rule
                        and rule_type == RuleType.EXPECTED_DATA_TYPE
                        and column_name in schema_by_name
                    ):
                        param_defaults = {"expected_type": schema_by_name[column_name]}
                    parameters = _RULE_PARAM_WIDGETS[rule_type](key_prefix, param_defaults)

                    st.session_state.setdefault(f"{key_prefix}_severity", RuleSeverity.ERROR)
                    severity = st.selectbox(
                        "Severity",
                        options=list(RuleSeverity),
                        format_func=lambda s: s.value,
                        key=f"{key_prefix}_severity",
                    )

                    if enabled:
                        try:
                            active_rules.append(
                                RuleDefinition(
                                    rule_id=f"{rule_type.value}__{column_name or 'dataset'}",
                                    column_name=column_name,
                                    rule_type=rule_type,
                                    parameters=parameters,
                                    severity=severity,
                                )
                            )
                        except ValidationError as exc:
                            rule_errors.append(f"**{label}**: {exc}")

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

            if st.button("Run rules", type="primary", disabled=not active_rules):
                rules_con = duckdb.connect()
                try:
                    try:
                        st.session_state["rule_results"] = evaluate_rules(
                            df, rules_con, active_rules
                        )
                    except RuleEngineError as exc:
                        st.session_state.pop("rule_results", None)
                        st.error(f"Could not evaluate rules: {exc}")
                finally:
                    rules_con.close()

            stored_results = st.session_state.get("rule_results")
            if stored_results:
                st.subheader("Rule results")
                for result in stored_results:
                    renderer = _STATUS_RENDERERS[result.status]
                    details = []
                    if result.offending_row_count is not None:
                        details.append(f"{result.offending_row_count} offending row(s)")
                    if result.observed_value is not None and result.expected_value is not None:
                        details.append(
                            f"observed: {result.observed_value}, expected: {result.expected_value}"
                        )
                    suffix = f" ({'; '.join(details)})" if details else ""
                    renderer(f"**{result.status.value.upper()}** — {result.explanation}{suffix}")
