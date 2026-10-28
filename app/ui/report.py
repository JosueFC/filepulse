"""The report view: the primary screen for a non-technical reader.

Order of the page, top to bottom: a one-sentence verdict, three counts, what
needs attention (worst first, in plain language), then everything that passed
and the technical numbers - collapsed. All wording comes from
app.core.report; this module only lays it out.
"""

import re
from datetime import date

import streamlit as st

from app.core.findings import CheckStatus
from app.core.report import Report, ReportItem, ReportSection
from app.core.report_export import render_html
from app.ui.findings_view import STATUS_RENDERERS, escape_markdown

_BADGE = {CheckStatus.FAIL: "PROBLEM", CheckStatus.WARNING: "CHECK", CheckStatus.PASS: "OK"}


def _render_item(item: ReportItem) -> None:
    STATUS_RENDERERS[item.status](
        f"**{_BADGE[item.status]}** · {escape_markdown(item.title)}\n\n"
        f"{escape_markdown(item.explanation)}"
    )
    if item.details:
        st.caption(f"Technical detail: {item.details}")


def _render_section(section: ReportSection) -> None:
    st.markdown(f"#### {section.title}")
    if not section.ran:
        st.info(section.not_run_message)
        return
    st.write(section.summary)
    for item in section.attention:
        _render_item(item)
    if section.passed:
        with st.expander(f"Passed checks ({len(section.passed)})"):
            for item in section.passed:
                _render_item(item)


def render_report(report: Report, *, stale_notes: list[str] | None = None) -> None:
    st.subheader("Report")
    st.caption(f"Dataset: {escape_markdown(report.dataset_name)}")

    for note in stale_notes or []:
        st.warning(note)

    if report.overall_status is None:
        st.info(
            f"{report.headline} Run the data quality rules and/or compare to a baseline "
            "below; the combined report appears here."
        )
    else:
        STATUS_RENDERERS[report.overall_status](f"**{report.headline}**")
        cols = st.columns(3)
        cols[0].metric("Problems", report.failures)
        cols[1].metric("Worth a look", report.warnings)
        cols[2].metric("Passed", report.passes)

    if report.overall_status is not None:
        slug = re.sub(r"[^a-z0-9]+", "_", report.dataset_name.lower()).strip("_") or "dataset"
        st.download_button(
            "Download report (HTML)",
            data=render_html(report, generated_on=date.today().isoformat()),
            file_name=f"{slug}_report.html",
            mime="text/html",
            key="download_report_html",
        )

    for section in report.sections:
        _render_section(section)

    if report.overview:
        with st.expander("About this file"):
            for label, value in report.overview:
                st.write(f"**{escape_markdown(label)}:** {escape_markdown(value)}")
