"""Unit tests for app.core.drift.segment_contribution.

Every expected contribution percentage in this file is computed by hand
(shown in each test's comments) from the synthetic data's actual numbers
— sums, differences, ratios — not just asserted to "look reasonable."
The identity `sum(change for segment) == total_change` is checked
explicitly where relevant, since it's the strongest possible correctness
check: segments partition the data completely, so their changes must sum
to exactly the total change, with no rounding slack beyond floating point.
"""

import pandas as pd
import pytest

from app.core.drift.segment_contribution import (
    SegmentContributionError,
    analyze_segment_contribution,
)

# --- The task's own worked example, reproduced exactly ---------------------


def test_matches_the_71_percent_worked_example():
    """Reproduces this task's own example almost verbatim: "71% of the
    decline came from Store 14, Furniture category."

    Baseline revenue: (14, Furniture)=200, (14, Electronics)=100, (20, Furniture)=150
        total = 450
    Current revenue:  (14, Furniture)=129, (14, Electronics)=100, (20, Furniture)=121
        total = 350
    Total change = 350 - 450 = -100 (a decline of 100)

    (14, Furniture): change = 129 - 200 = -71 -> contribution = -71 / -100 = 0.71 (71%)
    (14, Electronics): change = 100 - 100 = 0 -> contribution = 0 / -100 = 0.0
    (20, Furniture): change = 121 - 150 = -29 -> contribution = -29 / -100 = 0.29 (29%)

    0.71 + 0.0 + 0.29 = 1.0 exactly — the three segments fully explain
    100% of the decline, as they must (they partition all the data).
    """
    baseline = pd.DataFrame(
        {
            "store": ["14", "14", "20"],
            "category": ["Furniture", "Electronics", "Furniture"],
            "revenue": [200, 100, 150],
        }
    )
    current = pd.DataFrame(
        {
            "store": ["14", "14", "20"],
            "category": ["Furniture", "Electronics", "Furniture"],
            "revenue": [129, 100, 121],
        }
    )

    result = analyze_segment_contribution(baseline, current, "revenue", ["store", "category"])

    assert result.total_baseline == pytest.approx(450.0)
    assert result.total_current == pytest.approx(350.0)
    assert result.total_change == pytest.approx(-100.0)

    by_segment = {s.segment: s for s in result.segments}
    top_furniture = by_segment[(("store", "14"), ("category", "Furniture"))]
    assert top_furniture.change == pytest.approx(-71.0)
    assert top_furniture.contribution_pct == pytest.approx(0.71)

    other_furniture = by_segment[(("store", "20"), ("category", "Furniture"))]
    assert other_furniture.change == pytest.approx(-29.0)
    assert other_furniture.contribution_pct == pytest.approx(0.29)

    electronics = by_segment[(("store", "14"), ("category", "Electronics"))]
    assert electronics.change == pytest.approx(0.0)
    assert electronics.contribution_pct == pytest.approx(0.0)

    # The identity: segment changes must sum to exactly the total change.
    assert sum(s.change for s in result.segments) == pytest.approx(result.total_change)

    # And the top_segment convenience property picks the actual biggest driver.
    assert result.top_segment.segment == (("store", "14"), ("category", "Furniture"))
    assert result.top_segment.contribution_pct == pytest.approx(0.71)


def test_single_segment_responsible_for_entire_decline():
    """A simpler, even more explicit hand-check: one segment accounts for
    100% of the change, everything else is exactly unchanged.

    Baseline: (1,Furniture)=100, (1,Electronics)=200, (2,Furniture)=150, (2,Electronics)=50
        total = 500
    Current:  (1,Furniture)=30 (declined), the other three unchanged
        total = 30+200+150+50 = 430
    Total change = 430 - 500 = -70

    (1, Furniture): change = 30 - 100 = -70 -> contribution = -70 / -70 = 1.0 (100%)
    every other segment: change = 0 -> contribution = 0.0
    """
    baseline = pd.DataFrame(
        {
            "store": ["1", "1", "2", "2"],
            "category": ["Furniture", "Electronics", "Furniture", "Electronics"],
            "revenue": [100, 200, 150, 50],
        }
    )
    current = pd.DataFrame(
        {
            "store": ["1", "1", "2", "2"],
            "category": ["Furniture", "Electronics", "Furniture", "Electronics"],
            "revenue": [30, 200, 150, 50],
        }
    )

    result = analyze_segment_contribution(baseline, current, "revenue", ["store", "category"])

    assert result.total_change == pytest.approx(-70.0)
    assert result.top_segment.segment == (("store", "1"), ("category", "Furniture"))
    assert result.top_segment.contribution_pct == pytest.approx(1.0)
    assert result.top_segment.change == pytest.approx(-70.0)

    for s in result.segments:
        if s.segment != result.top_segment.segment:
            assert s.change == pytest.approx(0.0)
            assert s.contribution_pct == pytest.approx(0.0)


# --- Single dimension column -----------------------------------------------


def test_single_dimension_column():
    """Baseline: A=100, B=200 (total=300). Current: A=150, B=150 (total=300).
    Total change = 0, but individual segments moved in opposite directions:
    A: +50 -> with total_change=0, contribution_pct is defined as 0.0
       (not division by zero, not undefined behavior).
    B: -50 -> same, contribution_pct = 0.0.
    """
    baseline = pd.DataFrame({"region": ["A", "B"], "revenue": [100, 200]})
    current = pd.DataFrame({"region": ["A", "B"], "revenue": [150, 150]})

    result = analyze_segment_contribution(baseline, current, "revenue", ["region"])

    assert result.total_change == pytest.approx(0.0)
    by_segment = {s.segment: s for s in result.segments}
    assert by_segment[(("region", "A"),)].change == pytest.approx(50.0)
    assert by_segment[(("region", "A"),)].contribution_pct == pytest.approx(0.0)
    assert by_segment[(("region", "B"),)].change == pytest.approx(-50.0)
    assert by_segment[(("region", "B"),)].contribution_pct == pytest.approx(0.0)


def test_single_dimension_clear_majority_contributor():
    """Baseline: A=1000, B=1000 (total=2000). Current: A=1000, B=1900 (total=2900).
    Total change = +900, entirely from B.
    B: change = 900 -> contribution = 900/900 = 1.0 (100%)
    A: change = 0 -> contribution = 0.0
    """
    baseline = pd.DataFrame({"region": ["A", "B"], "revenue": [1000, 1000]})
    current = pd.DataFrame({"region": ["A", "B"], "revenue": [1000, 1900]})

    result = analyze_segment_contribution(baseline, current, "revenue", ["region"])

    assert result.total_change == pytest.approx(900.0)
    assert result.top_segment.segment == (("region", "B"),)
    assert result.top_segment.contribution_pct == pytest.approx(1.0)


# --- New / disappeared segments ---------------------------------------------


def test_brand_new_segment_gets_zero_baseline_value():
    """A segment with no rows at all in baseline: its baseline_value must
    be 0 (not null/missing), and its entire current value counts as
    "change."

    Baseline: A=100 (total=100). Current: A=100, C=50 (total=150, C is new).
    Total change = +50, entirely from C appearing.
    C: baseline=0, current=50, change=50 -> contribution = 50/50 = 1.0
    """
    baseline = pd.DataFrame({"region": ["A"], "revenue": [100]})
    current = pd.DataFrame({"region": ["A", "C"], "revenue": [100, 50]})

    result = analyze_segment_contribution(baseline, current, "revenue", ["region"])

    by_segment = {s.segment: s for s in result.segments}
    new_segment = by_segment[(("region", "C"),)]
    assert new_segment.baseline_value == pytest.approx(0.0)
    assert new_segment.current_value == pytest.approx(50.0)
    assert new_segment.change == pytest.approx(50.0)
    assert new_segment.contribution_pct == pytest.approx(1.0)


def test_disappeared_segment_gets_zero_current_value():
    """The mirror case: a segment with rows in baseline but none in
    current. Its current_value must be 0, and its entire baseline value
    counts as a (negative) change.

    Baseline: A=100, B=80 (total=180). Current: A=100 (total=100, B gone).
    Total change = -80, entirely from B disappearing.
    B: baseline=80, current=0, change=-80 -> contribution = -80/-80 = 1.0
    """
    baseline = pd.DataFrame({"region": ["A", "B"], "revenue": [100, 80]})
    current = pd.DataFrame({"region": ["A"], "revenue": [100]})

    result = analyze_segment_contribution(baseline, current, "revenue", ["region"])

    by_segment = {s.segment: s for s in result.segments}
    gone_segment = by_segment[(("region", "B"),)]
    assert gone_segment.baseline_value == pytest.approx(80.0)
    assert gone_segment.current_value == pytest.approx(0.0)
    assert gone_segment.change == pytest.approx(-80.0)
    assert gone_segment.contribution_pct == pytest.approx(1.0)


# --- Offsetting segments (opposite-direction contribution) -----------------


def test_segment_moving_opposite_direction_has_negative_contribution():
    """Baseline: A=100, B=100 (total=200). Current: A=160, B=80 (total=240).
    Total change = +40 (an increase).
    A: change = +60 -> contribution = 60/40 = 1.5 (150% — more than the
       net total, since B partially offset it)
    B: change = -20 -> contribution = -20/40 = -0.5 (-50%, moved opposite
       to the overall increase)
    1.5 + (-0.5) = 1.0 exactly.
    """
    baseline = pd.DataFrame({"region": ["A", "B"], "revenue": [100, 100]})
    current = pd.DataFrame({"region": ["A", "B"], "revenue": [160, 80]})

    result = analyze_segment_contribution(baseline, current, "revenue", ["region"])

    by_segment = {s.segment: s for s in result.segments}
    assert by_segment[(("region", "A"),)].contribution_pct == pytest.approx(1.5)
    assert by_segment[(("region", "B"),)].contribution_pct == pytest.approx(-0.5)
    assert sum(s.contribution_pct for s in result.segments) == pytest.approx(1.0)


# --- Ordering -----------------------------------------------------------


def test_segments_sorted_by_absolute_contribution_descending():
    baseline = pd.DataFrame({"region": ["A", "B", "C"], "revenue": [100, 100, 100]})
    current = pd.DataFrame({"region": ["A", "B", "C"], "revenue": [105, 150, 90]})
    # changes: A=+5, B=+50, C=-10; total_change=+45
    # contributions: A=5/45=0.111, B=50/45=1.111, C=-10/45=-0.222
    # sorted by |contribution| descending: B (1.111), C (0.222), A (0.111)

    result = analyze_segment_contribution(baseline, current, "revenue", ["region"])

    assert [s.segment[0][1] for s in result.segments] == ["B", "C", "A"]


# --- Validation -----------------------------------------------------------


def test_no_dimension_columns_raises_clear_error():
    baseline = pd.DataFrame({"region": ["A"], "revenue": [100]})
    current = pd.DataFrame({"region": ["A"], "revenue": [100]})

    with pytest.raises(SegmentContributionError, match="dimension column"):
        analyze_segment_contribution(baseline, current, "revenue", [])


def test_result_carries_metric_and_dimension_column_names():
    baseline = pd.DataFrame({"region": ["A"], "revenue": [100]})
    current = pd.DataFrame({"region": ["A"], "revenue": [110]})

    result = analyze_segment_contribution(baseline, current, "revenue", ["region"])

    assert result.metric_column == "revenue"
    assert result.dimension_columns == ("region",)


# --- Excess over the overall trend (review finding F4) ----------------------


def _trend_frames():
    # Baseline: A=1000, B=100, C=100 (total 1,200). Current total 1,440 = +20%.
    #   A 1000 -> 1195 (+195): expected +200 (20% of 1000), excess -5
    #   B  100 ->  100 (  +0): expected  +20,               excess -20
    #   C  100 ->  145 ( +45): expected  +20,               excess +25
    baseline = pd.DataFrame({"seg": ["A", "B", "C"], "rev": [1000, 100, 100]})
    current = pd.DataFrame({"seg": ["A", "B", "C"], "rev": [1195, 100, 145]})
    return baseline, current


def test_excess_change_separates_unusual_from_merely_large():
    baseline, current = _trend_frames()

    result = analyze_segment_contribution(baseline, current, "rev", ["seg"])
    by_seg = {s.segment[0][1]: s for s in result.segments}

    assert result.overall_change_pct == pytest.approx(0.20)
    assert by_seg["A"].expected_change == pytest.approx(200.0)
    assert by_seg["A"].excess_change == pytest.approx(-5.0)
    assert by_seg["B"].excess_change == pytest.approx(-20.0)
    assert by_seg["C"].excess_change == pytest.approx(25.0)
    # By raw change A dominates; by excess, C is the unusual one.
    assert result.top_segment.segment == (("seg", "A"),)
    assert result.top_excess_segment.segment == (("seg", "C"),)
    # The trend explains exactly the total; excesses cancel out.
    assert sum(s.expected_change for s in result.segments) == pytest.approx(result.total_change)
    assert sum(s.excess_change for s in result.segments) == pytest.approx(0.0, abs=1e-9)


def test_segment_without_baseline_has_no_growth_rate():
    baseline = pd.DataFrame({"seg": ["A"], "rev": [100]})
    current = pd.DataFrame({"seg": ["A", "NEW"], "rev": [100, 50]})

    result = analyze_segment_contribution(baseline, current, "rev", ["seg"])
    by_seg = {s.segment[0][1]: s for s in result.segments}

    assert by_seg["NEW"].change_pct is None
    assert by_seg["A"].change_pct == pytest.approx(0.0)


def test_no_baseline_total_means_no_trend_adjustment():
    baseline = pd.DataFrame({"seg": ["A"], "rev": [0]})
    current = pd.DataFrame({"seg": ["A"], "rev": [50]})

    result = analyze_segment_contribution(baseline, current, "rev", ["seg"])

    assert result.overall_change_pct is None
