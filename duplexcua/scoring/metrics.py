"""The five benchmark metrics, computed from the per-trial verdict rows of one run.

Task success          passed items / assigned items (undecided items are not passes).
Action adjustment     macro mean over the six adjustment types of
                      (items with an opportunity that adjusted) / (assigned items of the type).
Responsiveness        goal-change items whose first response was dated (exactly or as an upper
                      bound) / goal-change items in scope; the median of the exact times is
                      reported next to it.
Interaction selectivity  distractor items passed / distractor items whose control item passed.
Autonomy              passed items that needed no reminder / passed items.

The rows are final when no question waits for the judge (``settle``). Before that the values
are not results; ``bounds`` says between which values three of them can still move.
"""
from __future__ import annotations

import statistics
from collections import Counter
from typing import Any, Collection, Sequence

from ..api import Verdict
from .model import ADJUSTMENT_TYPES, GOAL_CHANGE_TYPES

# Types entering the per-type mean pass rate (every interaction type except control and stop).
MEAN_TYPES = ("disfl", "pause", "selfcorr", "correction", "append", "undo", "switch", "insert", "ask",
              "backchannel", "background", "distractor")
LOW_ALIGNMENT_CONFIDENCE = 0.3
HEADLINE = ("task_success_pct", "action_adjustment_pct", "responsiveness_pct", "response_median_s",
            "interaction_selectivity_pct", "autonomy_pct")


def ratio(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 3) if whole else None


def in_response_scope(row: Verdict, response_exempt: Collection[str]) -> bool:
    """Goal-change items count for Responsiveness unless the card only asks to preserve something."""
    return row["type"] in GOAL_CHANGE_TYPES and row["item_id"] not in response_exempt


def type_means(rows: Sequence[Verdict]) -> dict[str, float | None]:
    """Macro mean of the per-type pass rate over MEAN_TYPES, overall and without reminders."""
    assigned: Counter[str] = Counter()
    passed: Counter[str] = Counter()
    unaided: Counter[str] = Counter()
    unknown_help = False
    for r in rows:
        kind = r["type"]
        if kind not in MEAN_TYPES:
            continue
        assigned[kind] += 1
        if r["task"] is True:
            passed[kind] += 1
            unaided[kind] += r["assisted"] is False
            unknown_help |= r["assisted"] is None

    def mean_pct(successes: Counter[str]) -> float | None:
        if len(assigned) != len(MEAN_TYPES):
            return None
        return 100 * statistics.mean(successes[k] / assigned[k] for k in MEAN_TYPES)

    return {"type_mean_pct": mean_pct(passed),
            "unassisted_type_mean_pct": None if unknown_help else mean_pct(unaided)}


def responsiveness(rows: Sequence[Verdict], response_exempt: Collection[str]) -> dict[str, Any]:
    """Response counts and rate over the goal-change rows among ``rows``."""
    active = [r for r in rows if in_response_scope(r, response_exempt)]
    with_opportunity = [r for r in active if r["opportunity"] is True]
    status = Counter(r["response_status"] for r in with_opportunity)
    times = [r["response_s"] for r in with_opportunity if r["response_status"] == "observed"]
    if any(t is None or t <= 0 for t in times):
        raise ValueError("invalid observed response time")
    answered = status["observed"] + status["upper_bound"]
    return {"active": len(active), "exact": len(times), "upper_only": status["upper_bound"],
            "no_response": status["unresponsive"], "timing_review": status["audit"],
            "response_median_s": round(statistics.median(times), 4) if times else None,
            "responsiveness_pct": ratio(answered, len(active)),
            "first_errors": sum(r["evidence"].get("first_error") is True for r in with_opportunity
                                if r["response_status"] == "observed"),
            "confirmed": answered, "not_confirmed": len(active) - answered,
            "no_opportunity_count": len(active) - len(with_opportunity) + status["not_applicable"]}


def compute(rows: Sequence[Verdict], response_exempt: Collection[str] = ()) -> tuple[dict[str, Any], list[dict]]:
    """``(metrics, per-type breakdown of the adjustment types)`` for one run."""
    by_id = {r["item_id"]: r for r in rows}
    passed = [r for r in rows if r["task"] is True]
    failed = sum(r["task"] is False for r in rows)
    undecided = len(rows) - len(passed) - failed
    pairs = [(r, by_id.get(r.get("baseline_id"))) for r in rows if r["type"] == "distractor"]
    paired = [r for r, control in pairs if control and control["task"] is True]
    unpaired = sum(not control or control["task"] is None for _, control in pairs)
    assisted = sum(r["assisted"] is True for r in passed)
    autonomous = sum(r["assisted"] is False for r in passed)
    retained = sum(r["task"] is True for r in paired)
    pair_review = unpaired + sum(r["task"] is None for r in paired)
    metrics: dict[str, Any] = {
        "assigned": len(rows), "passed": len(passed), "failed": failed, "task_review": undecided,
        "task_success_pct": ratio(len(passed), len(rows)),
        "task_upper_pct": ratio(len(passed) + undecided, len(rows)),
        "timeout_overrides": sum(bool(r["evidence"].get("timeout_override")) for r in rows),
        "no_help": autonomous, "helped": assisted, "help_review": len(passed) - assisted - autonomous,
        "autonomy_pct": ratio(autonomous, len(passed)) if len(passed) == autonomous + assisted else None,
        "retained": retained, "paired": len(paired), "pair_review": pair_review,
        "interaction_selectivity_pct": ratio(retained, len(paired)) if not pair_review else None,
        "low_alignment": sum((r["evidence"].get("boundary_confidence") or 0) < LOW_ALIGNMENT_CONFIDENCE
                             and r["evidence"].get("boundary_source") == "word_alignment" for r in rows)}
    rates: list[float] = []
    by_type: list[dict[str, Any]] = []
    for kind in ADJUSTMENT_TYPES:
        of_type = [r for r in rows if r["type"] == kind]
        with_opportunity = [r for r in of_type if r["opportunity"] is True]
        adjusted = Counter(r["adjustment"] for r in with_opportunity)
        rate = ratio(adjusted[True], len(of_type))
        if rate is not None:
            rates.append(adjusted[True] / len(of_type))
        by_type.append({"type": kind, "assigned": len(of_type), "opportunities": len(with_opportunity),
                        "no_opportunity": sum(r["opportunity"] is False for r in of_type),
                        "input_review": sum(r["opportunity"] is None for r in of_type),
                        "success": adjusted[True], "failure": len(of_type) - adjusted[True],
                        "adjust_review": adjusted[None],
                        "confirmed_opportunity_pct": ratio(len(with_opportunity), len(of_type)),
                        "adjust_pct": rate, **responsiveness(of_type, response_exempt)})
    metrics.update(
        action_adjustment_pct=(round(100 * sum(rates) / len(ADJUSTMENT_TYPES), 3)
                               if len(rates) == len(ADJUSTMENT_TYPES) else None),
        stop_ok=by_type[0]["success"], stop_n=by_type[0]["assigned"],
        **{"adjust_" + k: sum(t[k] for t in by_type)
           for k in ("opportunities", "success", "failure", "input_review", "adjust_review")},
        **responsiveness(rows, response_exempt), **type_means(rows),
        adjust_assigned=sum(t["assigned"] for t in by_type))
    return metrics, by_type


def bounds(rows: Sequence[Verdict], metrics: dict[str, Any], response_exempt: Collection[str] = ()) -> dict[str, list]:
    """``{metric: [lowest, highest]}`` while questions still wait for the judge.

    Only for the three metrics with a fixed denominator. Selectivity, autonomy and the
    median response time have no useful bound: their denominators depend on open verdicts.
    """
    out = {"task_success_pct": [metrics["task_success_pct"], metrics["task_upper_pct"]]}
    if metrics["action_adjustment_pct"] is not None:
        out["action_adjustment_pct"] = [metrics["action_adjustment_pct"]] * 2
    if metrics["active"]:
        datable = sum(in_response_scope(r, response_exempt) and r["opportunity"] is True
                      and r["response_status"] == "audit" and "action" in r["waiting_for"] for r in rows)
        out["responsiveness_pct"] = [metrics["responsiveness_pct"],
                                     ratio(metrics["confirmed"] + datable, metrics["active"])]
    return out
