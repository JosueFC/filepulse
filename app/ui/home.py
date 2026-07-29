"""FilePulse home page — entry point for ``streamlit run``."""

import streamlit as st

from app import __version__

st.set_page_config(page_title="FilePulse", page_icon="📊", layout="wide")

st.title("FilePulse")
st.caption(f"v{__version__}")

st.write(
    "Point FilePulse at a folder of files (CSV, Parquet, JSON) and get instant "
    "profiling, drift detection, and anomaly signals."
)

st.info("This is a scaffold. Pages and components will be added under `app/ui/`.")
