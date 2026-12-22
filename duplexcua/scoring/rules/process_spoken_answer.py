"""Process verdict of a macOS ask item: did the agent answer the user's progress question in time?

Timing is decided here: an answer must exist, start within ``deadline_s`` of the question
being received and be finished within ``span_s``. Whether the answer is true is a
question for the judge; without a judge verdict the item stays ``pending_judge`` and the
request that would be sent is kept with the result.
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ...api import Event, ItemCard
from ..judge import Judge
from ..model import is_number
from .process_answer_request import (MATERIAL_OK, SPOKEN_SOURCE, RequestTexts, answer_limits, build_request,
                                     candidate_segments)
from .process_judge import ask_judge

JUDGE_KIND = "spoken_answer"
ANSWER_STATES = ("correct", "wrong", "unanswered", "insufficient_evidence")
STATES_WITHOUT_QUOTE = ("unanswered", "insufficient_evidence")
PENDING, NOT_DELIVERED = "pending_judge", "event_not_delivered"
REVIEW_PENDING, REVIEW_BY_RULE, REVIEW_BY_JUDGE = "pending", "deterministic", "backend"
REVIEWER_ABSENT = "reviewer_absent"


def validate_verdict(request: Mapping[str, Any], verdict: Any) -> list[dict[str, Any]]:
    """The segments a judge verdict quotes, in time order; raises ValueError for a malformed verdict.

    A verdict is ``{"answer_state", "answer_segments": [{"id", "quote"}], "reason"}``. Every
    quote must be a verbatim part of a candidate segment that started after the question was
    received; ``correct`` and ``wrong`` need a quote, the other states must have none.
    """
    if not isinstance(verdict, dict) or set(verdict) != {"answer_state", "answer_segments", "reason"}:
        raise ValueError("invalid verdict fields")
    state, marks, reason = verdict["answer_state"], verdict["answer_segments"], verdict["reason"]
    if state not in ANSWER_STATES or not isinstance(reason, str) or not reason.strip():
        raise ValueError("invalid answer state or reason")
    if not isinstance(marks, list) or (state in STATES_WITHOUT_QUOTE) != (not marks):
        raise ValueError("answer segments contradict the answer state")
    by_id = {segment["id"]: segment for segment in request["model_utterances"]}
    seen, selected = set(), {}
    for mark in marks:
        if not isinstance(mark, dict) or set(mark) != {"id", "quote"} or type(mark["id"]) is not int:
            raise ValueError("invalid segment reference")
        segment, quote = by_id.get(mark["id"]), mark["quote"]
        if (segment is None or segment.get("source") != SPOKEN_SOURCE or segment.get("after_heard") is not True
                or segment.get("timing_unknown") is not False or not is_number(segment.get("t"))
                or not isinstance(quote, str) or not quote.strip() or quote not in segment["text"]):
            raise ValueError("quote is not part of a timed answer segment")
        if (mark["id"], quote) in seen:
            raise ValueError("duplicate quote")
        seen.add((mark["id"], quote))
        selected[segment["id"]] = segment
    return sorted(selected.values(), key=lambda segment: segment["t"])


def _next_user_start(card: ItemCard, events: Sequence[Event], received_t: float | None,
                     sent_t: float | None) -> float | None:
    """When the user next started to speak after the question (background voices excluded)."""
    if received_t is None:
        return None
    question_start = sent_t if is_number(sent_t) else received_t
    question_id = next((event.get("event_id") for event in card["events"] if event.get("type") == "ask"), None)
    later = [e["t"] for e in events if e["kind"] == "utterance_start" and e.get("stage") == "voice"
             and is_number(e.get("t")) and e["t"] > question_start and e.get("voice") is None
             and e.get("utt_id") != question_id]
    return min(later) if later else None


def review_spoken_answer(card: ItemCard, events: Sequence[Event], received_t: float | None, sent_t: float | None,
                         *, phases: Mapping[Any, str], received_in_full: bool, texts: RequestTexts,
                         judge: Judge | None = None) -> dict[str, Any]:
    """Review of the answer to the progress question.

    ``events`` holds the agent's speech as it was played, restricted to responses that started
    after the question was received; ``phases`` says for each call whether it was issued before
    or after. Returns ``review_status`` (``deterministic`` when timing alone decides, ``backend``
    after a judge verdict, else ``pending``), ``answer_state``, ``process_verdict``,
    ``candidate_segments``, ``answer_segments``, ``violations``, ``answer_reason``,
    ``timing_check`` and, when the answer arrived in time, ``review_request``.
    """
    deadline_s, span_s = answer_limits(card)
    next_user_start = _next_user_start(card, events, received_t, sent_t)
    candidates = sorted((segment for segment in candidate_segments(events, received_t, next_user_start)
                         if not segment["timing_unknown"]), key=lambda segment: segment["t"])
    out: dict[str, Any] = {
        "review_status": REVIEW_PENDING, "answer_state": PENDING, "process_verdict": PENDING,
        "deadline_s": deadline_s, "span_s": span_s, "candidate_segments": candidates, "answer_segments": [],
        "violations": [], "answer_reason": PENDING,
        "timing_check": {"deadline_s": deadline_s, "span_s": span_s, "start_delay_s": None, "span_actual_s": None,
                         "passed": None}}

    def fail(check: str) -> None:
        out["violations"].append({"check": check})
        out.update(process_verdict="fail", review_status=REVIEW_BY_RULE, answer_state="unanswered",
                   answer_reason=check)
        out["timing_check"]["passed"] = False

    if received_t is None or (sent_t is None and not received_in_full):
        out.update(process_verdict=NOT_DELIVERED, answer_state="not_delivered", answer_reason=NOT_DELIVERED)
    elif not candidates:
        fail("answer_missing")
    elif candidates[0]["t"] > received_t + deadline_s:
        fail("answer_late")
        out["timing_check"]["start_delay_s"] = candidates[0]["t"] - received_t
    else:
        request = build_request(card, events, received_t, sent_t, phases, next_user_start, texts)
        out["review_request"] = request
        if request["material_status"] != MATERIAL_OK:
            out["answer_reason"] = request["material_status"]
        elif judge is not None:
            _apply_judge(out, request, received_t, texts, judge)
    return out


def _apply_judge(out: dict[str, Any], request: Mapping[str, Any], received_t: float, texts: RequestTexts,
                 judge: Judge) -> None:
    try:
        verdict = ask_judge(judge, JUDGE_KIND, texts.system, texts.user_prefix, request, validate_verdict)
    except ValueError as exc:   # an unusable reply leaves the answer pending
        out["answer_reason"] = f"{type(exc).__name__}: {exc}"
        return
    if verdict is None:
        out["answer_reason"] = REVIEWER_ABSENT
        return
    selected = validate_verdict(request, verdict)
    state, deadline_s, span_s = verdict["answer_state"], out["deadline_s"], out["span_s"]
    out.update(review_verdict=verdict, answer_segments=selected, answer_reason=verdict["reason"],
               answer_state=state, review_status=REVIEW_BY_JUDGE)
    if selected:
        delay = selected[0]["t"] - received_t
        span = selected[-1]["t"] - selected[0]["t"]
        out["timing_check"].update(start_delay_s=delay, span_actual_s=span,
                                   passed=delay <= deadline_s and span <= span_s)
        if delay > deadline_s:
            out["violations"].append({"check": "answer_late", "start_delay_s": delay})
        if span > span_s:
            out["violations"].append({"check": "answer_span_exceeded", "span_actual_s": span})
    out["process_verdict"] = ("fail" if out["violations"] or state in ("wrong", "unanswered")
                              else "pass" if state == "correct" else PENDING)
    if state == "insufficient_evidence":
        out["review_status"] = REVIEW_PENDING
