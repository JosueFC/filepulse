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


_MD_SPECIALS = "\\`*_[]()!<>#|~$"


def escape_markdown(text: str) -> str:
    """Backslash-escape Markdown/LaTeX syntax so data-derived text (column
    names, values, file names) is shown literally rather than interpreted
    (review finding M-7: a value like ``**x**`` or ``$a$`` changed the
    report's formatting)."""
    return "".join("\\" + ch if ch in _MD_SPECIALS else ch for ch in text)


def render_finding(finding: Finding, *, extra_details: list[str] | None = None) -> None:
    """Show one finding as a coloured banner: verdict, explanation, and a
    parenthesised "observed/expected" (plus any caller-supplied) detail."""
    details = [escape_markdown(d) for d in (extra_details or [])]
    pair = format_detail(finding)
    if pair:
        details.append(escape_markdown(pair))
    suffix = f" ({'; '.join(details)})" if details else ""
    STATUS_RENDERERS[finding.status](
        f"**{finding.status.value.upper()}** — {escape_markdown(finding.explanation)}{suffix}"
    )
