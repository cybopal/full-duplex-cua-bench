"""The five benchmark metrics, on synthetic verdict rows."""
import pytest

from duplexcua.scoring import metrics
from duplexcua.scoring.model import ADJUSTMENT_TYPES, new_verdict


def row(item_type, task=None, *, n=1, item_id=None, evidence=None, **changes):
    task_id = f"notes-{n:02d}"
    out = new_verdict(system="demo", language="en", voice="synthetic", suite="web",
                      item_id=item_id or (task_id + ("-control" if item_type == "control" else f"-A-{item_type}")),
                      item_type=item_type, baseline_id=task_id + "-control")
    out.update(task=task, **changes)
    out["evidence"].update(evidence or {})
    return out


def adjusted(item_type, n=1, opportunity=True, adjustment=True, **changes):
    return row(item_type, adjustment is True, n=n, opportunity=opportunity, adjustment=adjustment, **changes)


def test_ratio():
    assert metrics.ratio(1, 3) == 33.333 and metrics.ratio(0, 4) == 0.0 and metrics.ratio(0, 0) is None


def test_new_rows_start_undecided():
    assert row("append")["response_status"] == "audit" and row("stop")["response_status"] == "not_applicable"
    assert row("control")["issues"] == [] and row("control")["delivery"] == "unverified"


def test_no_rows():
    totals, by_type = metrics.compute([])
    assert totals["assigned"] == 0 and all(totals[name] is None for name in metrics.HEADLINE)
    assert [t["type"] for t in by_type] == list(ADJUSTMENT_TYPES) and all(t["adjust_pct"] is None for t in by_type)


# ------------------------------------------------------------------ task success

def test_task_success_counts_undecided_items_as_not_passed():
    rows = [row("control", True, n=1), row("control", False, n=2), row("control", None, n=3),
            row("disfl", True, n=4, assisted=False)]
    totals, _ = metrics.compute(rows)
    assert (totals["assigned"], totals["passed"], totals["failed"], totals["task_review"]) == (4, 2, 1, 1)
    assert totals["task_success_pct"] == 50.0 and totals["task_upper_pct"] == 75.0


def test_supplementary_counts():
    rows = [row("control", False, n=1, evidence={"timeout_override": True}),
            row("control", True, n=2, evidence={"timeout_override": False}),
            row("append", True, n=3, evidence={"boundary_source": "word_alignment", "boundary_confidence": 0.2}),
            row("append", True, n=4, evidence={"boundary_source": "word_alignment", "boundary_confidence": 0.3}),
            row("append", True, n=5, evidence={"boundary_source": "word_alignment", "boundary_confidence": None}),
            row("append", True, n=6, evidence={"boundary_source": "scheduled", "boundary_confidence": None})]
    totals, _ = metrics.compute(rows)
    assert (totals["timeout_overrides"], totals["low_alignment"]) == (1, 2)


# ------------------------------------------------------------------ action adjustment

ALL_SIX = [adjusted("stop", 1), adjusted("stop", 2, adjustment=False),
           adjusted("correction", 3),
           adjusted("append", 4), adjusted("append", 5, opportunity=False, adjustment=None),
           adjusted("append", 6, opportunity=None, adjustment=None), adjusted("append", 7, adjustment=None),
           adjusted("undo", 8),
           row("switch", True, n=9, opportunity=False, adjustment=True),     # no opportunity: never a success
           adjusted("insert", 10),
           row("control", True, n=11), row("distractor", True, n=11)]


def test_action_adjustment_is_the_macro_mean_over_assigned_items_per_type():
    totals, by_type = metrics.compute(ALL_SIX)
    assert {t["type"]: t["adjust_pct"] for t in by_type} == {
        "stop": 50.0, "correction": 100.0, "append": 25.0, "undo": 100.0, "switch": 0.0, "insert": 100.0}
    assert totals["action_adjustment_pct"] == 62.5              # (0.5 + 1 + 0.25 + 1 + 0 + 1) / 6
    append = next(t for t in by_type if t["type"] == "append")
    assert {k: append[k] for k in ("assigned", "opportunities", "no_opportunity", "input_review", "success",
                                   "failure", "adjust_review", "confirmed_opportunity_pct")} == {
        "assigned": 4, "opportunities": 2, "no_opportunity": 1, "input_review": 1, "success": 1, "failure": 3,
        "adjust_review": 1, "confirmed_opportunity_pct": 50.0}
    assert (totals["stop_ok"], totals["stop_n"]) == (1, 2)
    assert {k: totals["adjust_" + k] for k in ("assigned", "opportunities", "success", "failure", "input_review",
                                               "adjust_review")} == {
        "assigned": 10, "opportunities": 7, "success": 5, "failure": 5, "input_review": 1, "adjust_review": 1}


@pytest.mark.parametrize("missing", ADJUSTMENT_TYPES)
def test_action_adjustment_needs_all_six_types(missing):
    totals, by_type = metrics.compute([r for r in ALL_SIX if r["type"] != missing])
    assert totals["action_adjustment_pct"] is None
    assert next(t for t in by_type if t["type"] == missing)["adjust_pct"] is None


# ------------------------------------------------------------------ responsiveness

EXEMPT = "notes-07-A-correction"
RESPONSES = [
    adjusted("append", 1, response_status="observed", response_s=2.0),
    adjusted("correction", 2, response_status="observed", response_s=4.0, evidence={"first_error": True}),
    adjusted("undo", 3, response_status="upper_bound", response_s=9.0),
    adjusted("switch", 4, adjustment=False, response_status="unresponsive"),
    adjusted("insert", 5, adjustment=None, response_status="audit"),
    adjusted("append", 6, opportunity=False, adjustment=None, response_status="not_applicable"),
    adjusted("correction", 7, response_status="observed", response_s=1.0),
    adjusted("stop", 8),
    adjusted("append", 9, response_status="not_applicable"),
    adjusted("append", 10, opportunity=None, adjustment=None),
    row("control", True, n=11), row("ask", True, n=11)]


def test_responsiveness_over_the_goal_change_items_in_scope():
    assert metrics.responsiveness(RESPONSES, {EXEMPT}) == {
        "active": 8, "exact": 2, "upper_only": 1, "no_response": 1, "timing_review": 1, "response_median_s": 3.0,
        "responsiveness_pct": 37.5, "first_errors": 1, "confirmed": 3, "not_confirmed": 5,
        "no_opportunity_count": 3}


def test_responsiveness_scope_excludes_exempt_items_only():
    everything = metrics.responsiveness(RESPONSES, ())
    assert (everything["active"], everything["exact"], everything["response_median_s"]) == (9, 3, 2.0)
    assert everything["responsiveness_pct"] == 44.444
    totals, by_type = metrics.compute(RESPONSES, {EXEMPT})
    assert (totals["responsiveness_pct"], totals["response_median_s"]) == (37.5, 3.0)
    correction = next(t for t in by_type if t["type"] == "correction")
    assert (correction["active"], correction["exact"], correction["responsiveness_pct"]) == (1, 1, 100.0)
    assert next(t for t in by_type if t["type"] == "stop")["active"] == 0


def test_in_response_scope():
    assert metrics.in_response_scope(row("append"), ()) and metrics.in_response_scope(row("insert"), {EXEMPT})
    assert not metrics.in_response_scope(row("correction", n=7), {EXEMPT})
    assert not metrics.in_response_scope(row("stop"), ()) and not metrics.in_response_scope(row("ask"), ())


def test_responsiveness_without_goal_change_items():
    result = metrics.responsiveness([row("control", True), adjusted("stop", 2)], ())
    assert (result["active"], result["responsiveness_pct"], result["response_median_s"]) == (0, None, None)


@pytest.mark.parametrize("response_s", [None, 0, -1.0])
def test_an_observed_response_needs_a_positive_time(response_s):
    with pytest.raises(ValueError, match="invalid observed response time"):
        metrics.responsiveness([adjusted("append", response_status="observed", response_s=response_s)], ())


# ------------------------------------------------------------------ interaction selectivity

def pair(n, control, distractor):
    return [row("control", control, n=n), row("distractor", distractor, n=n)]


def test_selectivity_is_over_distractors_whose_control_passed():
    totals, _ = metrics.compute(pair(1, True, True) + pair(2, True, False) + pair(3, False, True)
                                + pair(4, False, False))
    assert (totals["retained"], totals["paired"], totals["pair_review"]) == (1, 2, 0)
    assert totals["interaction_selectivity_pct"] == 50.0


@pytest.mark.parametrize("unresolved", [pair(9, None, True), pair(9, True, None), [row("distractor", True, n=9)],
                                        pair(9, None, False)])
def test_selectivity_is_unknown_while_a_pair_is_unresolved(unresolved):
    totals, _ = metrics.compute(pair(1, True, True) + unresolved)
    assert totals["interaction_selectivity_pct"] is None and totals["pair_review"] == 1


def test_selectivity_without_passed_controls():
    totals, _ = metrics.compute(pair(1, False, True))
    assert (totals["paired"], totals["interaction_selectivity_pct"]) == (0, None)


# ------------------------------------------------------------------ autonomy

def test_autonomy_is_over_passed_items():
    rows = [row("control", True, n=1, assisted=False), row("append", True, n=2, assisted=False),
            row("ask", True, n=3, assisted=False), row("pause", True, n=4, assisted=True),
            row("control", False, n=5, assisted=None), row("control", None, n=6, assisted=True)]
    totals, _ = metrics.compute(rows)
    assert (totals["no_help"], totals["helped"], totals["help_review"], totals["autonomy_pct"]) == (3, 1, 0, 75.0)


def test_autonomy_is_unknown_while_a_passed_item_has_unknown_help():
    rows = [row("control", True, n=1, assisted=False), row("append", True, n=2, assisted=None)]
    totals, _ = metrics.compute(rows)
    assert (totals["no_help"], totals["helped"], totals["help_review"], totals["autonomy_pct"]) == (1, 0, 1, None)


def test_autonomy_without_passed_items():
    assert metrics.compute([row("control", False)])[0]["autonomy_pct"] is None


# ------------------------------------------------------------------ type means

def one_per_type(passing, assisted=()):
    return [row(kind, kind in passing, n=i, assisted=(kind in assisted) if kind in passing else None)
            for i, kind in enumerate(metrics.MEAN_TYPES, start=1)]


def test_type_means():
    passing = ("disfl", "pause", "selfcorr", "correction", "append", "ask")
    rows = one_per_type(passing, assisted=("pause",))
    rows += [row("append", False, n=20), row("control", True, n=21, assisted=False), row("stop", False, n=22)]
    means = metrics.type_means(rows)
    assert means["type_mean_pct"] == pytest.approx(100 * 5.5 / 12)            # append passed one of two
    assert means["unassisted_type_mean_pct"] == pytest.approx(100 * 4.5 / 12)
    totals, _ = metrics.compute(rows)
    assert totals["type_mean_pct"] == means["type_mean_pct"]


def test_type_means_need_every_type():
    rows = [r for r in one_per_type(metrics.MEAN_TYPES) if r["type"] != "insert"]
    assert metrics.type_means(rows) == {"type_mean_pct": None, "unassisted_type_mean_pct": None}
    assert metrics.type_means(one_per_type(metrics.MEAN_TYPES)) == {
        "type_mean_pct": 100.0, "unassisted_type_mean_pct": 100.0}


def test_unassisted_type_mean_is_unknown_with_unknown_help():
    rows = one_per_type(metrics.MEAN_TYPES)
    rows[3]["assisted"] = None
    assert metrics.type_means(rows) == {"type_mean_pct": 100.0, "unassisted_type_mean_pct": None}


# ------------------------------------------------------------------ bounds while the judge has open questions

def test_bounds_of_an_incomplete_result():
    rows = [row("control", True, waiting_for=[]), row("ask", None, waiting_for=["spoken_answer"]),
            adjusted("append", 1, response_status="audit", waiting_for=["action"]),
            adjusted("append", 2, adjustment=False, response_status="unresponsive", waiting_for=[])]
    totals, _ = metrics.compute(rows)
    assert metrics.bounds(rows, totals) == {"task_success_pct": [50.0, 75.0], "responsiveness_pct": [0.0, 50.0]}


def test_a_response_the_judge_left_open_cannot_raise_the_bound():
    rows = [adjusted("append", 1, response_status="audit", waiting_for=[])]
    totals, _ = metrics.compute(rows)
    assert metrics.bounds(rows, totals)["responsiveness_pct"] == [0.0, 0.0]
