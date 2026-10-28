"""The "Compare to Baseline" view: upload an earlier CSV, run the whole
drift suite against the currently loaded file, show one unified report.

Thin presentation layer — all logic is in app.core.drift.pipeline
(see docs/adr/0001).
"""

import io

import duckdb
import pandas as pd
import streamlit as st

from app.core.config import DatasetProject
from app.core.drift.pipeline import DriftConfig, DriftFinding, run_drift_checks
from app.core.errors import FilePulseError
from app.core.findings import CheckStatus
from app.core.ingestion import IngestionError, load_csv
from app.core.report import DRIFT_TYPE_LABELS
from app.ui import run_state
from app.ui.findings_view import escape_markdown, render_finding

DRIFT_FINDINGS_KEY = "drift_findings"


_STATUS_ORDER = {CheckStatus.FAIL: 0, CheckStatus.WARNING: 1, CheckStatus.PASS: 2}


def render_compare_to_baseline(
    current_df: pd.DataFrame, project: DatasetProject, current_digest: str
) -> tuple[list[DriftFinding] | None, bool]:
    """Render the whole section. `current_df` is the file loaded on the
    page (`current_digest` its content hash); the baseline is whatever the
    user uploads here.

    A stored report is shown only while the current file, baseline file,
    config and thresholds are the ones it was computed from (review C-1).

    Returns (findings, is_stale): the findings still valid for what is on
    screen (None if there are none), and whether an out-of-date run exists -
    the report view uses both."""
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
        run_state.clear(DRIFT_FINDINGS_KEY)
        st.info("Waiting for a baseline file to compare against.")
        return None, False

    baseline_bytes = baseline_file.getvalue()
    fingerprint = run_state.digest(
        current_digest,
        run_state.digest(baseline_bytes),
        project.to_json(),
        f"{null_pct!r}|{volume_pct!r}",
    )

    if st.button("Compare to baseline", type="primary"):
        try:
            baseline_df, _ = load_csv(io.BytesIO(baseline_bytes))
        except IngestionError as exc:
            run_state.clear(DRIFT_FINDINGS_KEY)
            st.error(f"Could not load baseline **{escape_markdown(baseline_file.name)}**: {exc}")
        else:
            try:
                run_state.store(
                    DRIFT_FINDINGS_KEY,
                    fingerprint,
                    run_drift_checks(
                        baseline_df,
                        current_df,
                        project,
                        DriftConfig(
                            null_rate_threshold=null_pct / 100,
                            volume_threshold=volume_pct / 100,
                        ),
                    ),
                )
            except (FilePulseError, duckdb.Error, ValueError, TypeError) as exc:
                run_state.clear(DRIFT_FINDINGS_KEY)
                st.error(f"Could not run drift checks: {escape_markdown(str(exc))}")

    findings, stale = run_state.fetch(DRIFT_FINDINGS_KEY, fingerprint)
    if stale:
        st.warning(
            "The drift report below is out of date - the current file, baseline, "
            "configuration or thresholds changed. Click **Compare to baseline** to refresh."
        )
    if findings:
        _render_report(findings)
    return (findings if findings is not None else None), stale


def _render_report(findings: list[DriftFinding]) -> None:
    drifted = [f for f in findings if f.status != CheckStatus.PASS]
    failures = sum(1 for f in findings if f.status == CheckStatus.FAIL)
    columns = st.columns(3)
    columns[0].metric("Findings", len(drifted))
    columns[1].metric("Failures", failures)
    columns[2].metric("Checks clean", len(findings) - len(drifted))

    if not drifted:
        st.success("No drift detected against the baseline.")

    with st.expander("Detailed drift report (technical view)"):
        # Worst first; within a status, keep the suite's own check order.
        for finding in sorted(findings, key=lambda f: _STATUS_ORDER[f.status]):
            render_finding(
                finding, extra_details=[f"check: {DRIFT_TYPE_LABELS[finding.drift_type]}"]
            )
