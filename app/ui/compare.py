"""The "Compare to Baseline" view: upload an earlier CSV, run the whole
drift suite against the currently loaded file, show one unified report.

Thin presentation layer — all logic is in app.core.drift.pipeline
(see docs/adr/0001).
"""

import pandas as pd
import streamlit as st

from app.core.config import DatasetProject
from app.core.drift.null_drift import NullDriftError
from app.core.drift.pipeline import DriftConfig, DriftFinding, DriftType, run_drift_checks
from app.core.drift.volume_drift import VolumeDriftError
from app.core.findings import CheckStatus
from app.core.ingestion import IngestionError, load_csv
from app.ui.findings_view import render_finding

DRIFT_FINDINGS_KEY = "drift_findings"

_TYPE_LABELS = {
    DriftType.SCHEMA: "Schema",
    DriftType.NULL_RATE: "Null rate",
    DriftType.VOLUME: "Volume",
    DriftType.CARDINALITY: "Cardinality",
    DriftType.DISTRIBUTION: "Distribution",
    DriftType.SEGMENT_CONTRIBUTION: "Segment contribution",
}

_STATUS_ORDER = {CheckStatus.FAIL: 0, CheckStatus.WARNING: 1, CheckStatus.PASS: 2}


def render_compare_to_baseline(current_df: pd.DataFrame, project: DatasetProject) -> None:
    """Render the whole section. `current_df` is the file loaded on the
    page; the baseline is whatever the user uploads here."""
    st.subheader("Compare to baseline")
    st.write(
        "Upload an earlier version of this dataset as the baseline. The file loaded above "
        "is treated as the *current* data."
    )

    baseline_file = st.file_uploader("Baseline CSV", type=["csv"], key="baseline_upload")

    with st.expander("Drift thresholds"):
        null_pct = st.number_input(
            "Null-rate change that counts as drift (percentage points)",
            min_value=0.0,
            max_value=100.0,
            value=10.0,
            key="drift_null_threshold",
        )
        volume_pct = st.number_input(
            "Row-count change that counts as drift (%)",
            min_value=0.0,
            value=10.0,
            key="drift_volume_threshold",
        )

    if baseline_file is None:
        st.session_state.pop(DRIFT_FINDINGS_KEY, None)
        st.info("Waiting for a baseline file to compare against.")
        return

    if st.button("Compare to baseline", type="primary"):
        try:
            baseline_df, _ = load_csv(baseline_file)
        except IngestionError as exc:
            st.session_state.pop(DRIFT_FINDINGS_KEY, None)
            st.error(f"Could not load baseline **{baseline_file.name}**: {exc}")
        else:
            try:
                st.session_state[DRIFT_FINDINGS_KEY] = run_drift_checks(
                    baseline_df,
                    current_df,
                    project,
                    DriftConfig(
                        null_rate_threshold=null_pct / 100,
                        volume_threshold=volume_pct / 100,
                    ),
                )
            except (NullDriftError, VolumeDriftError) as exc:
                st.session_state.pop(DRIFT_FINDINGS_KEY, None)
                st.error(f"Could not run drift checks: {exc}")

    findings: list[DriftFinding] | None = st.session_state.get(DRIFT_FINDINGS_KEY)
    if findings:
        _render_report(findings)


def _render_report(findings: list[DriftFinding]) -> None:
    drifted = [f for f in findings if f.status != CheckStatus.PASS]
    failures = sum(1 for f in findings if f.status == CheckStatus.FAIL)
    columns = st.columns(3)
    columns[0].metric("Findings", len(drifted))
    columns[1].metric("Failures", failures)
    columns[2].metric("Checks clean", len(findings) - len(drifted))

    if not drifted:
        st.success("No drift detected against the baseline.")

    st.subheader("Drift report")
    # Worst first; within a status, keep the suite's own check order.
    for finding in sorted(findings, key=lambda f: _STATUS_ORDER[f.status]):
        render_finding(finding, extra_details=[f"check: {_TYPE_LABELS[finding.drift_type]}"])
