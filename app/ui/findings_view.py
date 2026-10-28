"""Streamlit rendering shared by every kind of Finding (rule results and
drift findings alike) — one place decides how a verdict looks, so the two
report sections cannot drift apart visually.

Presentation only; the data shape lives in app.core.findings.
"""

import streamlit as st

from app.core.findings import CheckStatus, Finding, format_detail

STATUS_RENDERERS = {
    CheckStatus.PASS: st.success,
    CheckStatus.WARNING: st.warning,
    CheckStatus.FAIL: st.error,
}


def render_finding(finding: Finding, *, extra_details: list[str] | None = None) -> None:
    """Show one finding as a coloured banner: verdict, explanation, and a
    parenthesised "observed/expected" (plus any caller-supplied) detail."""
    details = list(extra_details or [])
    pair = format_detail(finding)
    if pair:
        details.append(pair)
    suffix = f" ({'; '.join(details)})" if details else ""
    STATUS_RENDERERS[finding.status](
        f"**{finding.status.value.upper()}** — {finding.explanation}{suffix}"
    )
