"""Export a `Report` as one self-contained HTML file.

Decision (recorded in the README): HTML, not PDF. It needs no extra tooling,
opens in any browser offline, prints to PDF from the browser, and is trivially
testable as text. The file has no scripts and no external resources (all CSS is
inline), so it cannot fetch anything when opened.

Every piece of text that came from the data (column names, values, file or
project names) is HTML-escaped. The review of v0.3 (finding M-7) showed such
text can contain markup; in a file that gets emailed to a client, that would be
worse than on screen.

Pure Python - no Streamlit imports. See docs/adr/0001.
"""

from __future__ import annotations

from html import escape

from app.core.findings import CheckStatus
from app.core.report import Report, ReportItem, ReportSection

_BADGE = {CheckStatus.FAIL: "PROBLEM", CheckStatus.WARNING: "CHECK", CheckStatus.PASS: "OK"}
_CLASS = {CheckStatus.FAIL: "fail", CheckStatus.WARNING: "warn", CheckStatus.PASS: "pass"}

_CSS = """
body{font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#1f2430;
background:#fff;max-width:860px;margin:2rem auto;padding:0 1rem;line-height:1.5}
h1{font-size:1.6rem;margin-bottom:.2rem}h2{font-size:1.2rem;margin-top:2rem}
.meta{color:#667085;font-size:.9rem}
.verdict{padding:1rem 1.2rem;border-radius:8px;font-weight:600;margin:1.2rem 0}
.counts{display:flex;gap:2rem;margin:1rem 0}.counts div{font-size:.85rem;color:#667085}
.counts b{display:block;font-size:1.8rem;color:#1f2430}
.item{border-left:5px solid;border-radius:4px;padding:.6rem 1rem;margin:.7rem 0}
.item .title{font-weight:600}.item .detail{color:#667085;font-size:.85rem;margin-top:.3rem}
.fail{background:#fdecea;border-color:#c62828}.warn{background:#fff8e1;border-color:#b26a00}
.pass{background:#e8f5e9;border-color:#2e7d32}
.verdict.fail{color:#8e1b1b}.verdict.warn{color:#7a4a00}.verdict.pass{color:#1b5e20}
.verdict.none{background:#eef0f4;color:#344054}
details{margin:.8rem 0}summary{cursor:pointer;color:#344054}
dl{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem}dt{font-weight:600}
dd{margin:0}
@media print{details{display:block}details>summary{display:none}}
"""


def _item_html(item: ReportItem) -> str:
    cls = _CLASS[item.status]
    detail = (
        f'<div class="detail">Technical detail: {escape(item.details)}</div>'
        if item.details
        else ""
    )
    return (
        f'<div class="item {cls}"><div class="title">{_BADGE[item.status]} &middot; '
        f"{escape(item.title)}</div><div>{escape(item.explanation)}</div>{detail}</div>"
    )


def _section_html(section: ReportSection) -> str:
    parts = [f"<h2>{escape(section.title)}</h2>"]
    if not section.ran:
        parts.append(f'<p class="meta">{escape(section.not_run_message)}</p>')
        return "\n".join(parts)
    parts.append(f"<p>{escape(section.summary)}</p>")
    parts.extend(_item_html(i) for i in section.attention)
    if section.passed:
        parts.append(
            f"<details><summary>Passed checks ({len(section.passed)})</summary>"
            + "".join(_item_html(i) for i in section.passed)
            + "</details>"
        )
    return "\n".join(parts)


def render_html(report: Report, *, generated_on: str | None = None) -> str:
    """Return the complete HTML document. `generated_on` (e.g. "2026-10-28") is
    passed in, not read from the clock, so the output is reproducible."""
    verdict_class = "none" if report.overall_status is None else _CLASS[report.overall_status]
    meta = f"Dataset: {escape(report.dataset_name)}"
    if generated_on:
        meta += f" &middot; Generated {escape(generated_on)}"

    counts = ""
    if report.overall_status is not None:
        counts = (
            '<div class="counts">'
            f"<div><b>{report.failures}</b>Problems</div>"
            f"<div><b>{report.warnings}</b>Worth a look</div>"
            f"<div><b>{report.passes}</b>Passed</div></div>"
        )

    overview = ""
    if report.overview:
        rows = "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in report.overview)
        overview = f"<h2>About this file</h2><dl>{rows}</dl>"

    body = "\n".join(
        [
            "<h1>FilePulse report</h1>",
            f'<div class="meta">{meta}</div>',
            f'<div class="verdict {verdict_class}">{escape(report.headline)}</div>',
            counts,
            *(_section_html(s) for s in report.sections),
            overview,
        ]
    )
    title = escape(f"FilePulse report - {report.dataset_name}")
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title}</title><style>{_CSS}</style></head>\n"
        f"<body>\n{body}\n</body></html>\n"
    )
