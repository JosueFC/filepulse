"""Regression tests for the independent review of v0.3 (docs/review-v0.3.md).

One test (or a few) per accepted finding, named by its review ID. Each was
written from the reviewer's reproduction and failed before the fix.
"""

import io
import math

import duckdb
import numpy as np
import pandas as pd
import pytest

from app.core.config import ConfigError, DatasetProject, create_dataset_project
from app.core.drift.distribution_drift import detect_distribution_drift
from app.core.drift.pipeline import run_drift_checks
from app.core.drift.segment_contribution import analyze_segment_contribution
from app.core.findings import CheckStatus
from app.core.ingestion import IngestionError, infer_column_type, load_csv
from app.core.profiler import profile_dataset
from app.core.rules.engine import evaluate_rules
from app.core.rules.schema import RuleConfigError, RuleDefinition, rules_from_json


def _csv(text: str) -> pd.DataFrame:
    return load_csv(io.StringIO(text))[0]


def _frame_csv(df: pd.DataFrame) -> pd.DataFrame:
    return _csv(df.to_csv(index=False))


def _rule(rule_type: str, column: str, **parameters) -> RuleDefinition:
    return RuleDefinition(
        rule_id="r", column_name=column, rule_type=rule_type, parameters=parameters
    )


def _drift(base: pd.DataFrame, cur: pd.DataFrame, **project_kwargs):
    project = DatasetProject(name="t", primary_key="id", date_column="day", **project_kwargs)
    return run_drift_checks(base, cur, project)


def _of(findings, drift_type: str):
    return [f for f in findings if f.drift_type.value == drift_type]


# --- H-1: non-numeric "metric" values ---------------------------------------


def test_h1_min_value_does_not_pass_when_values_are_not_numeric():
    df = _csv('id,sales\n1,"$-1,200.50"\n2,"-$5"\n')

    result = evaluate_rules(df, duckdb.connect(), [_rule("min_value", "sales", min_value=0)])[0]

    assert result.status != CheckStatus.PASS
    assert "non-numeric" in result.explanation


def test_h1_min_value_reports_unparseable_count_alongside_real_violations():
    df = _csv("id,sales\n1,5\n2,-3\n3,abc\n")

    result = evaluate_rules(df, duckdb.connect(), [_rule("min_value", "sales", min_value=0)])[0]

    assert result.status == CheckStatus.FAIL
    assert result.offending_row_count == 1
    assert "1 non-numeric" in result.explanation


def test_h1_distribution_drift_with_text_metric_is_a_finding_not_a_crash():
    base = _csv("id,day,price\n" + "".join(f"{i},2024-01-01,{i}.5\n" for i in range(30)))
    cur = _csv("id,day,price\n" + "".join(f'{i},2024-01-01,"${i}.50"\n' for i in range(30)))

    findings = _drift(base, cur, metric_columns=("price",))

    dist = _of(findings, "distribution")
    assert dist and dist[0].status == CheckStatus.WARNING
    assert "price" in dist[0].explanation


def test_h1_distribution_detector_raises_a_filepulse_error_for_text():
    from app.core.drift.distribution_drift import DistributionDriftError

    with pytest.raises(DistributionDriftError):
        detect_distribution_drift(["$1", "$2", "$3"], [1.0, 2.0, 3.0])


# --- H-2 / H-4: dimension dtype handling ------------------------------------------


def test_h2_integer_dimension_with_a_blank_is_not_reported_as_new_and_gone():
    base = "id,day,store\n" + "".join(f"{i},2024-01-01,{i % 3 + 1}\n" for i in range(6))
    cur = base.replace("5,2024-01-01,3", "5,2024-01-01,")

    findings = _drift(_csv(base), _csv(cur), dimension_columns=("store",))

    assert all(f.status == CheckStatus.PASS for f in _of(findings, "cardinality"))


def test_h4_dimension_changing_type_does_not_abort_the_suite():
    base = pd.DataFrame(
        {"id": range(40), "day": "2024-01-01", "store": [1, 2] * 20, "sales": np.arange(40.0)}
    )
    cur = base.assign(sales=base.sales * 3, store=base.store.astype(object))
    cur.loc[0, "store"] = "unknown"

    findings = _drift(
        _frame_csv(base), _frame_csv(cur), dimension_columns=("store",), metric_columns=("sales",)
    )

    schema = {f.finding_id: f for f in _of(findings, "schema")}
    assert schema["schema:type:store"].status == CheckStatus.FAIL
    assert _of(findings, "segment_contribution")


def test_h4_one_failing_check_becomes_a_warning_instead_of_aborting(monkeypatch):
    import app.core.drift.pipeline as pipeline

    def boom(*args, **kwargs):
        raise duckdb.Error("simulated engine failure")

    monkeypatch.setattr(pipeline, "analyze_segment_contribution", boom)
    base = pd.DataFrame({"id": range(40), "day": "2024-01-01", "s": ["a", "b"] * 20, "m": 1.0})
    cur = base.assign(m=5.0)

    findings = _drift(
        _frame_csv(base), _frame_csv(cur), dimension_columns=("s",), metric_columns=("m",)
    )

    failed = [f for f in findings if "Could not run" in f.explanation]
    assert failed and failed[0].status == CheckStatus.WARNING


# --- H-3: near-zero net change ----------------------------------------------------


def _redistribution_frames():
    rng = np.random.default_rng(0)
    a, b = rng.normal(100, 10, 500), rng.normal(100, 10, 500)
    base = pd.DataFrame(
        {
            "id": range(1000),
            "day": "2024-01-01",
            "store": ["A"] * 500 + ["B"] * 500,
            "sales": np.r_[a, b].round(2),
        }
    )
    cur = base.copy()
    cur.loc[:499, "sales"] = (a * 0.5).round(2)
    cur.loc[500:, "sales"] = (b + a * 0.5).round(2)
    cur.loc[999, "sales"] -= round(cur.sales.sum() - base.sales.sum(), 2)
    return _frame_csv(base), _frame_csv(cur)


def test_h3_net_zero_change_is_reported_as_redistribution_not_a_huge_percentage():
    base, cur = _redistribution_frames()

    findings = _drift(base, cur, dimension_columns=("store",), metric_columns=("sales",))

    contribution = _of(findings, "segment_contribution")
    assert contribution
    text = contribution[0].explanation
    assert "redistribut" in text.lower()
    assert "%" not in text.replace("0%", "")  # no absurd share quoted


def test_h3_total_change_equals_sum_of_segment_changes_exactly():
    base, cur = _redistribution_frames()

    result = analyze_segment_contribution(base, cur, "sales", ["store"])

    assert math.isclose(
        result.total_change, math.fsum(s.change for s in result.segments), abs_tol=1e-6
    )
    assert all(abs(s.contribution_pct) < 1e6 for s in result.segments)


# --- M-3: deterministic ordering ------------------------------------------------------


def test_m3_tied_segments_are_ordered_deterministically():
    base = pd.DataFrame({"store": list("ABC") * 100, "sales": 1})
    cur = base.copy()
    for store, delta in (("A", 1), ("B", -1), ("C", 1)):
        cur.loc[cur.index[cur.store == store][:10], "sales"] += delta

    tops = {
        analyze_segment_contribution(
            base.sample(frac=1, random_state=i),
            cur.sample(frac=1, random_state=50 + i),
            "sales",
            ["store"],
        ).top_segment.segment[0][1]
        for i in range(15)
    }

    assert tops == {"A"}  # positive-aligned first, then label order


# --- H-6 / M-11: headers ---------------------------------------------------------------


@pytest.mark.parametrize(
    "header",
    ["id,Sales,sales", "id,sales, sales", "id,sales,sales"],
)
def test_h6_m11_colliding_headers_are_rejected_with_a_clear_error(header):
    with pytest.raises(IngestionError, match="(?i)duplicate|same name"):
        load_csv(io.StringIO(header + "\n1,2,3\n"))


# --- M-1: threshold boundary -----------------------------------------------------------


@pytest.mark.parametrize("before,after", [(10, 20), (20, 30), (30, 40), (60, 70), (70, 80)])
def test_m1_exactly_ten_points_of_null_rate_change_is_never_flagged(before, after):
    def make(n_null):
        return _frame_csv(
            pd.DataFrame(
                {"id": range(100), "day": "2024-01-01", "x": [None] * n_null + [1] * (100 - n_null)}
            )
        )

    findings = _drift(make(before), make(after))

    assert all(f.status == CheckStatus.PASS for f in _of(findings, "null_rate"))


# --- M-2: future dates -------------------------------------------------------------------


def test_m2_a_future_dated_row_cannot_hide_stale_data():
    df = _csv("id,day\n1,2020-01-01\n2,2020-02-01\n3,2099-12-31\n")

    result = evaluate_rules(df, duckdb.connect(), [_rule("max_date_age", "day", max_age_days=30)])[
        0
    ]

    assert result.status == CheckStatus.FAIL
    assert "future" in result.explanation


# --- M-6: untrusted config values -----------------------------------------------------------


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity"])
def test_m6_non_finite_numbers_are_rejected_in_rule_json(literal):
    text = f'[{{"rule_id":"m","column_name":"v","rule_type":"min_value","parameters":{{"min_value":{literal}}}}}]'

    with pytest.raises(RuleConfigError):
        rules_from_json(text)


@pytest.mark.parametrize(
    "payload",
    [
        '{"name":"p","primary_key":"id","date_column":"d","dimension_columns":"store"}',
        '{"name":5,"primary_key":"id","date_column":"d"}',
        '{"name":"p","primary_key":"id","date_column":"d","metric_columns":null}',
    ],
)
def test_m6_project_json_with_wrong_types_raises_config_error(payload):
    with pytest.raises(ConfigError):
        DatasetProject.from_json(payload)


# --- M-8: benign type flips ----------------------------------------------------------------------


def test_m8_integer_to_float_is_a_warning_not_a_failure():
    base = "id,day,sales\n" + "".join(f"{i},2024-01-01,{100 + i}\n" for i in range(50))
    cur = base.replace("7,2024-01-01,107", "7,2024-01-01,107.50")

    schema = _of(_drift(_csv(base), _csv(cur)), "schema")

    flipped = [f for f in schema if f.finding_id == "schema:type:sales"]
    assert flipped and flipped[0].status == CheckStatus.WARNING


def test_m8_empty_column_getting_filled_is_a_warning_not_a_failure():
    base = "id,day,promo\n" + "".join(f"{i},2024-01-01,\n" for i in range(50))
    cur = "id,day,promo\n" + "".join(f"{i},2024-01-01,{i % 2}\n" for i in range(50))

    schema = _of(_drift(_csv(base), _csv(cur)), "schema")

    flipped = [f for f in schema if f.finding_id == "schema:type:promo"]
    assert flipped and flipped[0].status == CheckStatus.WARNING


def test_m8_numeric_to_text_is_still_a_failure():
    base = "id,day,price\n" + "".join(f"{i},2024-01-01,{i}.5\n" for i in range(20))
    cur = "id,day,price\n" + "".join(f'{i},2024-01-01,"${i}.50"\n' for i in range(20))

    schema = _of(_drift(_csv(base), _csv(cur)), "schema")

    assert [f.status for f in schema if f.finding_id == "schema:type:price"] == [CheckStatus.FAIL]


# --- L-1 / L-2 / L-3 / L-4 -------------------------------------------------------------------------


def test_l1_single_column_csv_loads():
    df, schema = load_csv(io.StringIO("id\n1\n2\n3\n"))

    assert list(df.columns) == ["id"] and len(df) == 3


def test_l1_country_code_NA_is_not_treated_as_missing():
    df = _csv("id,country\n1,NA\n2,FR\n")

    assert df["country"].tolist() == ["NA", "FR"]


def test_l2_null_keys_are_not_counted_as_duplicates():
    df = _csv("id,v\n1,a\n,b\n,c\n")

    result = evaluate_rules(df, duckdb.connect(), [_rule("uniqueness", "id")])[0]

    assert result.status == CheckStatus.PASS


def test_l2_profiler_does_not_count_null_keys_as_duplicate_groups():
    df = _csv("id,day\n1,2024-01-01\n,2024-01-02\n,2024-01-03\n")
    project = DatasetProject(name="t", primary_key="id", date_column="day")

    assert profile_dataset(df, project).primary_key_duplicate_group_count == 0


def test_l3_cardinality_finding_lists_only_the_first_values():
    base = _csv("id,day,email\n" + "".join(f"{i},2024-01-01,a{i}\n" for i in range(500)))
    cur = _csv("id,day,email\n" + "".join(f"{i},2024-01-01,b{i}\n" for i in range(500)))

    findings = _drift(base, cur, dimension_columns=("email",))

    text = _of(findings, "cardinality")[0].explanation
    assert len(text) < 600 and "more" in text


def test_l4_overlapping_or_duplicate_roles_are_rejected():
    cols = ["id", "day", "a", "b"]
    with pytest.raises(ConfigError):
        create_dataset_project(
            name="t",
            primary_key="id",
            date_column="day",
            available_columns=cols,
            dimension_columns=["a"],
            metric_columns=["a"],
        )
    with pytest.raises(ConfigError):
        create_dataset_project(
            name="t",
            primary_key="id",
            date_column="day",
            available_columns=cols,
            metric_columns=["b", "b"],
        )


def test_l4_pass_finding_ids_cannot_collide_with_a_column_named_ok():
    df = _frame_csv(pd.DataFrame({"id": range(40), "day": "2024-01-01", "ok": np.arange(40.0)}))

    ids = [f.finding_id for f in _drift(df, df, metric_columns=("ok",))]

    assert len(ids) == len(set(ids))
    assert "distribution:ok" not in ids


def test_infer_column_type_still_distinguishes_text_dates_quickly():
    long_text = pd.Series([f"Customer {i}" for i in range(5000)])

    assert infer_column_type(long_text) == "string"
