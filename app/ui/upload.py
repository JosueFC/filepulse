"""Streamlit page: upload a CSV, preview its inferred schema, and configure
which columns play which role (primary key / date / dimensions / metrics).

This module is a thin presentation layer. All parsing, validation, and type
inference live in app.core.ingestion and app.core.config — see docs/adr/0001
for why.
"""

import pandas as pd
import streamlit as st

from app.core.config import (
    ConfigError,
    DatasetProject,
    create_dataset_project,
    validate_against_schema,
)
from app.core.ingestion import IngestionError, load_csv, schema_to_dataframe
from app.core.profiler import profile_dataset

st.set_page_config(page_title="FilePulse — Upload", page_icon="📤", layout="wide")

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
            else:
                st.success(f"Configuration **{project.name}** is valid.")
                st.json(project.to_dict())
                st.download_button(
                    "Download config as JSON",
                    data=project.to_json(),
                    file_name=f"{project.name.strip().replace(' ', '_').lower()}_config.json",
                    mime="application/json",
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
                    dup_col1.metric(
                        "Duplicated key values", report.primary_key_duplicate_group_count
                    )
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
