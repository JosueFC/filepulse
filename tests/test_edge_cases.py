"""Edge-case QA (Day 22): messy files and awkward data must produce a clear
message or a sensible finding - never a traceback, and never silent nonsense.

Part 1 feeds malformed files to ingestion. Part 2 runs awkward-but-loadable
data through profiler, rules, drift and the report/export. Part 3 pins the
specific defects this QA pass found.
"""

import io

import duckdb
import pandas as pd
import pytest

from app.core.config import DatasetProject
from app.core.drift.distribution_drift import detect_distribution_drift
from app.core.drift.pipeline import run_drift_checks
from app.core.drift.segment_contribution import analyze_segment_contribution
from app.core.ingestion import IngestionError, load_csv
from app.core.profiler import profile_dataset
from app.core.report import build_report
from app.core.report_export import render_html
from app.core.rules.engine import evaluate_rules
from app.core.rules.schema import RuleDefinition, RuleSeverity, RuleType

# --- Part 1: malformed files ---------------------------------------------------

MALFORMED = {
    "empty": b"",
    "whitespace only": b"   \n\n",
    "header only": b"a,b,c\n",
    "header only, no newline": b"a,b,c",
    "latin-1 text": "a,b\ncaf\xe9,1\n".encode("latin-1"),
    "utf-16 text": "a,b\n1,2\n".encode("utf-16"),
    "binary junk": bytes(range(256)) * 4,
    "NUL byte in a cell": b"a,b\n1,\x002\n",
    "row with too many fields": b"a,b\n1,2,3\n4,5\n",
    "row with too few fields": b"a,b,c\n1,2\n",
    "unterminated quote": b'a,b\n"x,1\n2,3\n',
    "duplicate header": b"a,a\n1,2\n",
    "headers differing only by case": b"Sales,sales\n1,2\n",
    "only commas": b",,\n,,\n",
    "cell over the field limit": b"a,b\n" + b"x" * 200_000 + b",1\n",
}


@pytest.mark.parametrize("name", MALFORMED)
def test_malformed_files_give_a_clear_error_not_a_traceback(name):
    with pytest.raises(IngestionError) as excinfo:
        load_csv(io.BytesIO(MALFORMED[name]))

    assert str(excinfo.value).strip()  # a message a person can read


LOADABLE = {
    "byte order mark": b"\xef\xbb\xbfa,b\n1,2\n",
    "semicolon": b"a;b\n1;2\n",
    "tab": b"a\tb\n1\t2\n",
    "pipe": b"a|b\n1|2\n",
    "quoted newline": b'a,b\n"x\ny",1\n',
    "blank header cell": b"a,,c\n1,2,3\n",
    "numeric headers": b"1,2\n3,4\n",
    "all-blank column": b"a,b\n1,\n2,\n",
    "trailing blank lines": b"a,b\n1,2\n\n\n",
    "single column": b"a\n1\n2\n",
    "CRLF line endings": b"a,b\r\n1,2\r\n",
    "text that looks numeric": b"a\ninf\n-inf\nnan\n",
    "mixed types": b"a\n1\nx\n2.5\n",
    "integer beyond 64 bits": b"a\n99999999999999999999999\n1\n",
    "emoji and accents": "a,b\n\U0001f600,ü\n".encode(),
    "date mixed with text": b"d\n2024-01-01\nnot a date\n",
}


@pytest.mark.parametrize("name", LOADABLE)
def test_awkward_but_valid_files_load(name):
    df, schema = load_csv(io.BytesIO(LOADABLE[name]))

    assert len(df) >= 1
    assert len(schema) == len(df.columns)


def test_unreadable_encoding_message_tells_the_user_what_to_do():
    with pytest.raises(IngestionError, match="CSV UTF-8"):
        load_csv(io.BytesIO(MALFORMED["latin-1 text"]))


def test_nul_bytes_are_rejected_as_not_text():
    with pytest.raises(IngestionError, match="NUL"):
        load_csv(io.BytesIO(MALFORMED["NUL byte in a cell"]))


# --- Part 2: awkward data through the whole chain ------------------------------

PROJECT = DatasetProject(
    name="t",
    primary_key="id",
    date_column="d",
    dimension_columns=("g",),
    metric_columns=("m",),
)
HEADER = "id,d,g,m\n"


def _rules():
    spec = [
        (RuleType.UNIQUENESS, "id", {}),
        (RuleType.NOT_NULL, "g", {}),
        (RuleType.MIN_VALUE, "m", {"min_value": 0}),
        (RuleType.MAX_DATE_AGE, "d", {"max_age_days": 30}),
        (RuleType.NULL_RATE_THRESHOLD, "m", {"max_null_rate": 0.1}),
        (RuleType.COLUMN_PRESENCE, "m", {}),
        (RuleType.EXPECTED_DATA_TYPE, "m", {"expected_type": "float"}),
        (RuleType.ROW_COUNT_RANGE, None, {"min_rows": 1}),
    ]
    return [
        RuleDefinition(
            rule_id=f"{t.value}__{c}",
            column_name=c,
            rule_type=t,
            parameters=p,
            severity=RuleSeverity.ERROR,
        )
        for t, c, p in spec
    ]


def _load(text: str) -> pd.DataFrame:
    return load_csv(io.BytesIO(text.encode()))[0]


PAIRS = {
    "single row": (HEADER + "1,2024-01-01,a,1\n", HEADER + "1,2024-01-01,a,1\n"),
    "all-blank metric": (
        HEADER + "1,2024-01-01,a,\n2,2024-01-02,b,\n",
        HEADER + "1,2024-01-01,a,\n",
    ),
    "all-blank dimension": (
        HEADER + "1,2024-01-01,,1\n2,2024-01-02,,2\n",
        HEADER + "1,2024-01-01,,1\n",
    ),
    "all-blank key": (HEADER + ",2024-01-01,a,1\n,2024-01-02,b,2\n", HEADER + ",2024-01-01,a,1\n"),
    "all-blank date": (HEADER + "1,,a,1\n2,,b,2\n", HEADER + "1,,a,1\n"),
    "unreadable dates": (HEADER + "1,foo,a,1\n2,bar,b,2\n", HEADER + "1,x,a,1\n"),
    "constant metric": (
        HEADER + "1,2024-01-01,a,5\n2,2024-01-02,b,5\n",
        HEADER + "1,2024-01-01,a,5\n",
    ),
    "infinite metric": (
        HEADER + "1,2024-01-01,a,inf\n2,2024-01-02,b,1\n",
        HEADER + "1,2024-01-01,a,1\n",
    ),
    "huge integer": (
        HEADER + "1,2024-01-01,a,99999999999999999999999\n",
        HEADER + "1,2024-01-01,a,1\n",
    ),
    "text in metric": (
        HEADER + "1,2024-01-01,a,abc\n2,2024-01-02,b,def\n",
        HEADER + "1,2024-01-01,a,1\n",
    ),
    "currency in metric": (HEADER + "1,2024-01-01,a,$1.5\n", HEADER + "1,2024-01-01,a,1\n"),
    "negative metric": (HEADER + "1,2024-01-01,a,-5\n", HEADER + "1,2024-01-01,a,-1\n"),
    "zero baseline": (
        HEADER + "1,2024-01-01,a,0\n2,2024-01-02,b,0\n",
        HEADER + "1,2024-01-01,a,5\n",
    ),
    "future dates": (HEADER + "1,2999-01-01,a,1\n", HEADER + "1,2024-01-01,a,1\n"),
    "tiny vs large": (
        HEADER + "1,2024-01-01,a,1\n",
        HEADER + "".join(f"{i},2024-01-01,a,1\n" for i in range(3000)),
    ),
    "many distinct values": (
        HEADER + "".join(f"{i},2024-01-01,g{i},1\n" for i in range(2000)),
        HEADER + "".join(f"{i},2024-01-01,h{i},1\n" for i in range(2000)),
    ),
    "columns missing in current": (HEADER + "1,2024-01-01,a,1\n", "id,d,g\n1,2024-01-01,a\n"),
    "columns missing in baseline": ("id,d,g\n1,2024-01-01,a\n", HEADER + "1,2024-01-01,a,1\n"),
    "extra and reordered columns": (
        HEADER + "1,2024-01-01,a,1\n",
        "m,z,g,d,id\n1,9,a,2024-01-01,1\n",
    ),
    "names differ by case": (HEADER + "1,2024-01-01,a,1\n", "ID,D,G,M\n1,2024-01-01,a,1\n"),
}


@pytest.mark.parametrize("name", PAIRS)
def test_awkward_data_flows_through_checks_and_report_without_crashing(name):
    baseline, current = (_load(t) for t in PAIRS[name])
    findings = run_drift_checks(baseline, current, PROJECT)

    results = []
    profile = None
    if {"id", "d", "g", "m"} <= set(current.columns):
        profile = profile_dataset(current, PROJECT)
        con = duckdb.connect()
        try:
            results = evaluate_rules(current, con, _rules())
        finally:
            con.close()

    html = render_html(build_report("t", profile, results, findings))

    assert findings  # every run says *something*, even if it is "clean"
    assert "<html" in html and "Traceback" not in html


# --- Part 3: defects found by this pass -----------------------------------------


def test_infinite_values_are_left_out_of_profile_statistics():
    df = pd.DataFrame(
        {
            "id": [1, 2, 3],
            "d": ["2024-01-01"] * 3,
            "g": ["a", "b", "a"],
            "m": [float("inf"), 1.0, 2.0],
        }
    )

    summary = profile_dataset(df, PROJECT).metric_summaries[0]

    # Statistics cover the finite values (1 and 2) only; no crash on any DuckDB.
    assert summary.mean == 1.5
    assert summary.min == 1.0 and summary.max == 2.0
    assert summary.std == pytest.approx(0.7071, abs=1e-3)


def test_infinite_values_are_ignored_by_distribution_drift():
    result = detect_distribution_drift(
        [1.0, 2.0, 3.0, float("inf")], [1.0, 2.0, 3.0, float("-inf")], column_name="m"
    )

    assert result.baseline_size == 3 and result.current_size == 3
    assert result.statistic == 0.0


def test_infinite_values_do_not_break_segment_contribution():
    base = pd.DataFrame({"g": ["a", "b"], "m": [1.0, 1.0]})
    cur = pd.DataFrame({"g": ["a", "b"], "m": [float("inf"), 3.0]})

    result = analyze_segment_contribution(base, cur, "m", ["g"])

    assert result.total_change == pytest.approx(1.0)  # b: +2, a: -1 (inf ignored)
    assert all(abs(s.excess_change) < 1e6 for s in result.segments)


def test_blank_segment_is_labelled_blank_not_none():
    baseline = _load(HEADER + "".join(f"{i},2024-01-01,,{10 + i % 3}\n" for i in range(30)))
    current = _load(HEADER + "".join(f"{i},2024-01-01,,{100 + i % 3}\n" for i in range(30)))

    explanation = next(
        f.explanation
        for f in run_drift_checks(baseline, current, PROJECT)
        if "came from" in f.explanation
    )

    assert "g=(blank)" in explanation
    assert "None" not in explanation
