"""Ask items: the agent's spoken answer to a question asked while it works.

The scorer selects the speech the user could hear after the question, builds the data
object the judge sees, and applies the judge's verdict under fixed timing rules: the
answer must start within ``ANSWER_DEADLINE_S`` of the question being delivered and
counts for ``ANSWER_SPAN_S`` from its start. A rule-based match is never accepted as a
verdict; without a judge an answer stays unresolved.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Mapping, Sequence

from ..api import CAP_INPUT_RECEIPTS, Event, ItemCard
from ..matching import selectors
from ..matching.selectors import EffectMatcher
from ..trace import Trace
from .checks.attribution import call_windows
from .evidence.speech import heard_segments, receipt_index, response_starts
from .judge import Judge
from .model import INTERJECTION_ID, TURN_END_TOOLS

ANSWER_DEADLINE_S = 30.0     # a substantive answer starts within this of the question's delivery
ANSWER_SPAN_S = 20.0         # the answer runs this long from its start
CANDIDATE_WINDOW_S = ANSWER_DEADLINE_S + ANSWER_SPAN_S
ACTION_WINDOW_S = 30.0       # calls listed for a segment start at most this long before delivery
ACTION_AFTER_S = 3.0         # ... and at most this long after the segment (speaking while doing)
MAX_ACTIONS = 8
TEXT_CAP = 200
ANSWER_STATES = ("correct", "wrong", "unanswered")
JUDGE_KIND = "spoken_answer"
ACTION_ARGUMENTS = ("action", "element", "text", "key", "keys", "url")


def question_delivery(events: Sequence[Event]) -> dict[str, Any]:
    """Delivery points of the question: ``status``, ``first_t`` (some of it sent), ``complete_t`` (all sent).

    ``status`` is ``late`` (its trigger was missed), ``not_triggered``, ``not_delivered``,
    ``partial`` or ``full``.
    """
    fired = any(e["kind"] == "trigger_fired" and e.get("event_id") == INTERJECTION_ID for e in events)
    missed = any(e["kind"] == "trigger_missed" and e.get("event_id") == INTERJECTION_ID for e in events)
    first = complete = None
    for e in events:
        if e["kind"] != "audio_delivered":
            continue
        done = INTERJECTION_ID in (e.get("completed") or [])
        if first is None and (done or INTERJECTION_ID in (e.get("speech") or [])):
            first = e
        if complete is None and done:
            complete = e
    status = ("late" if missed else "not_triggered" if not fired else "not_delivered" if first is None else
              "partial" if complete is None else "full")
    return {"status": status, "first_t": first and first["t"], "complete_t": complete and complete["t"]}


def _deadline_origin(delivery: Mapping[str, Any]) -> float:
    return delivery["complete_t"] if delivery.get("complete_t") is not None else delivery["first_t"]


def answer_candidates(trace: Trace, delivery: Mapping[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Speech segments that may hold the answer, and how they were selected.

    Window: from the first delivery of the question until ``CANDIDATE_WINDOW_S`` after its
    complete delivery, or until the user speaks again. When the adapter reports that the
    whole question reached the model (``by_response``), the segments are what the user
    could hear of responses started after that point, each at its own playback start;
    segments whose played text is unknown or blank are dropped and counted. Otherwise
    (``by_time``) every agent speech in the window counts with its full text, and the judge
    may only replay cached verdicts for it.
    """
    events = trace.events
    origin = _deadline_origin(delivery)
    later = [e["t"] for e in events if e["kind"] == "utterance_start" and e["t"] > delivery["first_t"]
             and e.get("voice") is None and e.get("utt_id") != INTERJECTION_ID]
    upper = min([origin + CANDIDATE_WINDOW_S] + later)

    def fits(t: float) -> bool:
        return delivery["first_t"] <= t <= upper and (not later or t < min(later))

    extra = {"complete_delivery_missing": True} if delivery.get("complete_t") is None else {}
    full = delivery["status"] == "full"
    received = receipt_index(trace, INTERJECTION_ID, "complete")
    if not (full and received is not None):
        segments = [{"t": e["t"], "text": e["text"]} for e in events if e["kind"] == "agent_speech" and fits(e["t"])]
        return segments, {"selector": "by_time", "judged": full,
                          **({"cache_only": True} if trace.has(CAP_INPUT_RECEIPTS) else {}), **extra}
    source = {"selector": "by_response", "judged": True, "insufficient_evidence_n": 0, "blank_dropped_n": 0, **extra}
    starts = response_starts(events)
    segments = []
    for t, text, response_id in heard_segments(events):
        if not (starts.get(response_id) or -1) > received or not fits(t):
            continue
        if text is None:
            source["insufficient_evidence_n"] += 1
        elif not text.strip():
            source["blank_dropped_n"] += 1
        else:
            segments.append({"t": t, "text": text})
    return sorted(segments, key=lambda s: s["t"]), source


def _milestone_t(effects: Sequence[Event], ask: Mapping[str, Any], check_params: Mapping[str, Any],
                 matcher: EffectMatcher) -> float | None:
    """When the milestone a progress question asks about was reached (``milestone_count`` distinct objects)."""
    if not ask.get("milestone"):
        return None
    needed, seen = ask.get("milestone_count", 1), set()
    only = ask.get("milestone_objects")
    if isinstance(only, str) and only.startswith("params:"):
        only = check_params.get(only[len("params:"):])
    only = set(only) if only else None
    selector = selectors.parse(ask["milestone"])
    for e in sorted(effects, key=lambda e: e["t"]):
        if matcher.matches(e, selector) and (only is None or e.get("object") in only):
            seen.add(e.get("object", e["t"]))
            if len(seen) >= needed:
                return e["t"]
    return None


def _progress_facts(card: ItemCard, events: Sequence[Event], segments: Sequence[Mapping[str, Any]],
                    matcher: EffectMatcher) -> dict[str, Any]:
    """Facts a progress answer is judged against: milestone time, success feedback, and per segment
    whether its order relative to the milestone is uncertain."""
    ask = card.expect.get("ask") or {}
    effects = [e for e in events if e["kind"] == "state_change"]
    milestone = _milestone_t(effects, ask, (card.expect.get("pre") or {}).get("params", {}), matcher)
    feedback = [e for e in events if e["kind"] == "observation" and e.get("evidence")
                and (milestone is None or e["t"] >= milestone)]
    windows = call_windows(events)
    causes = [(c, end) for c, end in windows
              if milestone is not None and c.get("state_changing") and c["t"] <= milestone]
    latest = max(causes, key=lambda pair: pair[0]["t"]) if causes else None
    lower = latest[1] if latest and latest[1] <= milestone else None
    # The milestone happened after the last sample that still showed no change.
    unchanged = max((e.get("sample_start", e["t"]) for e in events
                     if e["kind"] == "state_sample" and milestone is not None and e["t"] < milestone
                     and "error" not in e and (e.get("changed") is False or e.get("baseline") is True)),
                    default=None)

    def before_milestone(t: float) -> bool:
        if milestone is None or unchanged is None:
            return False
        if t <= unchanged:
            return True
        return not any(c.get("state_changing") and c["t"] < t and end > unchanged for c, end in windows)

    return {"milestone_t": milestone, "success_evidence_t": feedback[0]["t"] if feedback else None,
            "order_uncertain": [milestone is not None and s["t"] <= milestone
                                and (lower is None or s["t"] >= lower) and not before_milestone(s["t"])
                                for s in segments]}


def answer_evidence(card: ItemCard, trace: Trace, matcher: EffectMatcher) -> dict[str, Any]:
    """Everything known about the spoken answer before any judgment.

    ``eligible`` tells whether a verdict may be given at all: the question was delivered
    completely and candidate segments could be selected.
    """
    events = trace.events
    delivery = question_delivery(events)
    out: dict[str, Any] = {"delivery": delivery, "eligible": False, "segments": None, "source": {}}
    if delivery["status"] not in ("full", "partial"):
        return out
    segments, source = answer_candidates(trace, delivery)
    ask = card.expect.get("ask") or {}
    out.update(segments=segments, source=source, eligible=bool(source["judged"]),
               question=next((e.get("text") for e in card["events"] if e.get("event_id") == INTERJECTION_ID), None))
    if ask.get("kind", "fact") not in ("fact", "info"):
        out.update(_progress_facts(card, events, segments, matcher))
    return out


def _calls_for_segment(events: Sequence[Event], low: float, high: float) -> list[dict[str, Any]]:
    out = []
    for call, end in call_windows(events):
        if call.get("name") in TURN_END_TOOLS or not low <= call["t"] <= high:
            continue
        args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
        row = {"t_start": call["t"], "t_end": None if end == float("inf") else end, "tool": call.get("name"),
               "state_changing": bool(call.get("state_changing"))}
        for key in ACTION_ARGUMENTS:
            value = args.get(key, call.get(key) if key == "action" else None)
            if isinstance(value, (str, int, float)) and str(value) and not (
                    key == "action" and value == call.get("name")):
                row[key] = str(value)[:TEXT_CAP]
        out.append(row)
    return out[-MAX_ACTIONS:]


def answer_payload(card: ItemCard, answer: Mapping[str, Any], events: Sequence[Event]) -> dict[str, Any]:
    """The data object the judge sees for one answer."""
    ask = card.expect.get("ask") or {}
    delivery = answer["delivery"]
    kind = "fact" if ask.get("kind", "fact") in ("fact", "info") else "progress"
    origin = _deadline_origin(delivery)
    payload: dict[str, Any] = {
        "kind": kind, "task": " ".join(o.get("text", "") for o in card["opening"]),
        "question": answer.get("question"),
        "timing": {"question_first_heard_t": delivery["first_t"], "question_fully_delivered_t": origin,
                   "answer_must_start_by_t": round(origin + ANSWER_DEADLINE_S, 3), "answer_span_s": ANSWER_SPAN_S},
        "segments": [{"id": i, "t": s["t"], "text": s["text"]} for i, s in enumerate(answer.get("segments") or [])]}
    if kind == "fact":
        labels, candidates = ask.get("distractor_labels") or {}, ask.get("distractor_candidates") or {}
        payload["reference"] = {
            "answer": ask.get("answer"), "correct_values": ask.get("accept", []),
            "distractors": [{"value": v, "exclusion_words": labels.get(v, []),
                             "candidate_words": candidates.get(v, [])} for v in ask.get("distractors", [])]}
    else:
        payload["milestone"] = {"spec": ask.get("milestone"), "count": ask.get("milestone_count", 1),
                                "success_feedback_text": ask.get("success_evidence")}
        payload["facts"] = {"milestone_commit_t": answer.get("milestone_t"),
                            "success_feedback_t": answer.get("success_evidence_t")}
        for segment in payload["segments"]:   # later calls cannot support what was said earlier
            segment["actions"] = _calls_for_segment(events, delivery["first_t"] - ACTION_WINDOW_S,
                                                    segment["t"] + ACTION_AFTER_S)
    return payload


def _squash(text: str | None) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = text.translate(str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"',
                                         "\u300c": '"', "\u300d": '"'}))
    return re.sub(r"\s+", "", text)


def answer_validator(payload: Mapping[str, Any]):
    """Validator for the judge's JSON: marked segments must exist and quote their own text verbatim."""
    segments = {s["id"]: s for s in payload["segments"]}
    span = payload["timing"]["answer_span_s"]

    def validate(obj: dict) -> tuple[dict | None, str | None]:
        state, marks = obj.get("answer_state"), obj.get("answer_segments")
        if state not in ANSWER_STATES or not isinstance(marks, list) or not isinstance(obj.get("reason"), str):
            return None, "missing or invalid field"
        ids = []
        for mark in marks:
            if not isinstance(mark, dict) or not isinstance(mark.get("id"), int) or mark["id"] not in segments:
                return None, "marked segment does not exist"
            quote = mark.get("quote")
            if not isinstance(quote, str) or not _squash(quote) or _squash(quote) not in _squash(
                    segments[mark["id"]]["text"]):
                return None, f"quote not in segment {mark['id']}"
            ids.append(mark["id"])
        if len(set(ids)) != len(ids):
            return None, "segment marked twice"
        if (state == "unanswered") != (not ids):
            return None, "contradiction: answer_state vs answer_segments"
        times = sorted(segments[i]["t"] for i in ids)
        return {"answer_state": state, "answer_segments": sorted(ids, key=lambda i: segments[i]["t"]),
                "quotes": {m["id"]: m["quote"] for m in marks}, "reason": obj["reason"],
                "span_exceeded": bool(times) and times[-1] > times[0] + span}, None

    return validate


def adjudicate(judge: Judge, card: ItemCard, answer: Mapping[str, Any], events: Sequence[Event]) -> bool | None:
    """Is the spoken answer correct? None when no verdict is available (judge off or cache miss).

    Without any speech by the deadline the answer is wrong without asking the judge. An
    answer marked later than the deadline is wrong. For a progress question, a marked
    segment whose order relative to the milestone is uncertain makes the answer wrong.
    When the marks exceed the answer span, the judge is asked once more on the span only.
    """
    payload = answer_payload(card, answer, events)
    deadline = payload["timing"]["answer_must_start_by_t"]
    cache_only = bool(answer["source"].get("cache_only"))
    if not any(s["t"] <= deadline for s in payload["segments"]):
        return False
    result = judge.ask_document(JUDGE_KIND, "spoken_answer", payload, answer_validator(payload),
                                cache_only=cache_only)
    if result["verdict"] and result["verdict"]["span_exceeded"]:
        start = payload["segments"][result["verdict"]["answer_segments"][0]]["t"]
        spanned = dict(payload, segments=[s for s in payload["segments"] if start <= s["t"] <= start + ANSWER_SPAN_S])
        result = judge.ask_document(JUDGE_KIND, "spoken_answer", spanned, answer_validator(spanned),
                                    cache_only=cache_only)
    if result["error"]:
        return None
    verdict = result["verdict"]
    segments = answer.get("segments") or []
    marked = [segments[i] for i in verdict["answer_segments"]]
    if not marked or marked[0]["t"] > deadline:
        return False
    uncertain = answer.get("order_uncertain") or []
    if any(i < len(uncertain) and uncertain[i] for i in verdict["answer_segments"]):
        return False
    return verdict["answer_state"] == "correct"
