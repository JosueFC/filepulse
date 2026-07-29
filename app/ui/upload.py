"""Streamlit page: upload a CSV and preview its inferred schema.

This module is a thin presentation layer. All parsing, validation, and type
inference live in app.core.ingestion — see docs/adr/0001 for why.
"""

import streamlit as st

from app.core.ingestion import IngestionError, load_csv, schema_to_dataframe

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
        st.dataframe(schema_to_dataframe(schema), use_container_width=True, hide_index=True)

        st.subheader("Preview")
        st.dataframe(df.head(20), use_container_width=True)
