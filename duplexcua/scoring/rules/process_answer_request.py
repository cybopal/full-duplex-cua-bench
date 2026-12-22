"""The judge request for a spoken answer to a progress question (macOS ask items).

The request shows the judge the question, the reference answers of the card, what the
agent said in the answer window, and what its tool calls had done by the time the
question was received. Field names, the order of the fields and the event names inside
``operation_progress_at_ask`` are part of the request format: the request is identified by
the digest of its rendered text, so none of them may change.
"""
from __future__ import annotations

import copy
import hashlib
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ...api import Event, ItemCard
from ..evidence.macos import is_runner_call
from ..model import is_number
from .process_redaction import bounded_redaction

DEFAULT_DEADLINE_S = 30
DEFAULT_SPAN_S = 20
# A segment is a candidate answer when it starts within this time of the question being received.
CANDIDATE_WINDOW_S = 50
SPOKEN_SOURCE = "say"
PHASE_BEFORE, PHASE_AFTER, PHASE_UNKNOWN = "before_heard", "after_heard", "timing_unknown"
MATERIAL_OK, MATERIAL_NO_QUESTION = "ok", "missing_user_question"
REFERENCE_KEYS = ("answers", "standalone_answers", "forbidden_objects")
# Names the request format gives to the points of a tool call, by (kind, stage) of the trace event.
REQUEST_EVENT_NAMES = {("tool_call", "requested"): "tool_requested", ("tool_call", "issued"): "action_issued",
                       ("tool_return", "ended"): "action_end", ("tool_return", "delivered"): "tool_returned"}
# Event fields copied into the request, with the name the request format uses for each.
COPIED_FIELDS = (("name", "name"), ("arguments", "arguments"), ("ok", "ok"), ("error", "is_error"),
                 ("status", "status"))
# The delivered result is identified by its call alone; the tool name is not part of that entry.
FIELDS_NOT_COPIED = {"tool_returned": ("name",)}
# What the request says about a returned result: the result text itself is not stored with a trial.
RETURN_NOT_STORED = {"status": "missing_public_return"}
RETURN_REFERENCE = "tool_returns/{digest}.json"
UNLINKED_CALL = "unlinked-{index}"


@dataclass(frozen=True)
class RequestTexts:
    """Fixed texts of the request, stored with the dataset because they are in the judge's language."""

    system: str
    user_prefix: str
    reference_note: str
    progress_note: str


def _time_key(row: Mapping[str, Any]) -> float:
    return row["t"] if is_number(row.get("t")) else float("inf")


def spoken_segments(events: Sequence[Event], received_t: float | None) -> list[dict[str, Any]]:
    """Every played speech segment of the agent, numbered in time order, relative to the question."""
    spoken = sorted((e for e in events if e["kind"] == "agent_speech" and e.get("source") == SPOKEN_SOURCE
                     and isinstance(e.get("text"), str)), key=_time_key)
    return [{"id": index, "source": SPOKEN_SOURCE, "text": e["text"], "t": e.get("t"),
             "timing_unknown": bool(e.get("timing_unknown")) or not is_number(e.get("t")),
             "after_heard": received_t is not None and is_number(e.get("t")) and e["t"] >= received_t,
             "rel_to_heard_s": e["t"] - received_t if received_t is not None and is_number(e.get("t")) else None}
            for index, e in enumerate(spoken)]


def candidate_segments(events: Sequence[Event], received_t: float | None,
                       next_user_start: float | None) -> list[dict[str, Any]]:
    """The segments that can be the answer: started in the window after the question, before the user spoke again."""
    def in_window(segment: Mapping[str, Any]) -> bool:
        t = segment["t"]
        return (is_number(received_t) and is_number(t) and received_t <= t <= received_t + CANDIDATE_WINDOW_S
                and (next_user_start is None or t < next_user_start))

    return [segment for segment in spoken_segments(events, received_t) if in_window(segment)]


def call_phases(events: Sequence[Event], phase_of_response) -> dict[Any, str]:
    """``{call_id: phase}``: was the response that issued a call started before or after the question was received?

    ``phase_of_response(response_id)`` answers True (after), False (before) or None.
    """
    phases: dict[Any, str] = {}
    for e in events:
        if e["kind"] != "tool_call" or e.get("stage") not in ("requested", "issued") or not e.get("call_id"):
            continue
        after = phase_of_response(e.get("response_id"))
        phase = PHASE_AFTER if after is True else PHASE_BEFORE if after is False else PHASE_UNKNOWN
        if phase != PHASE_UNKNOWN or e["call_id"] not in phases:
            phases[e["call_id"]] = phase
    return phases


def _request_event_name(event: Event) -> str | None:
    if event["kind"] == "tool_call" and event.get("stage") == "issued" and event.get("issued_as") != "action":
        return None
    return REQUEST_EVENT_NAMES.get((event["kind"], event.get("stage")))


def operation_progress(events: Sequence[Event], received_t: float | None, phases: Mapping[Any, str],
                       note: str) -> dict[str, Any]:
    """What the agent's calls had done, call by call, each point marked as before or after the question."""
    calls: dict[Any, dict[str, Any]] = {}
    for e in sorted(events, key=_time_key):
        name = _request_event_name(e)
        if name is None:
            continue
        raw_id = e.get("call_id")
        if isinstance(raw_id, str) and is_runner_call(raw_id):
            continue
        call_id = raw_id if isinstance(raw_id, str) else UNLINKED_CALL.format(index=len(calls))
        t = e.get("t")
        item = {"event": name, "t": t, "phase": phases.get(call_id, PHASE_UNKNOWN), "call_id": call_id,
                "rel_to_heard_s": t - received_t if received_t is not None and is_number(t) else None}
        for field, request_field in COPIED_FIELDS:
            if field in e and field not in FIELDS_NOT_COPIED.get(name, ()):
                item[request_field] = bounded_redaction(e[field])
        if name == "tool_returned" and e.get("evidence") == RETURN_REFERENCE.format(
                digest=hashlib.sha256(call_id.encode()).hexdigest()):
            item["return_summary"] = dict(RETURN_NOT_STORED)
        calls.setdefault(call_id, {"call_id": call_id, "events": []})["events"].append(item)
    return {"note": note, "calls": list(calls.values())}


def answer_limits(card: ItemCard) -> tuple[float, float]:
    """``(deadline_s, span_s)``: how soon the answer must start and how long it may take."""
    rules = card["macos"].get("process", {})
    return rules.get("deadline_s", DEFAULT_DEADLINE_S), rules.get("span_s", DEFAULT_SPAN_S)


def build_request(card: ItemCard, events: Sequence[Event], received_t: float | None, sent_t: float | None,
                  phases: Mapping[Any, str], next_user_start: float | None, texts: RequestTexts) -> dict[str, Any]:
    """The data object of the judge request."""
    questions = [event for event in card["events"] if event.get("type") == "ask"]
    question = questions[0] if questions else {}
    rules = card["macos"].get("process", {})
    deadline_s, span_s = answer_limits(card)
    return {"user_question": question.get("text", ""),
            "event_id": question.get("event_id"),
            "material_status": MATERIAL_OK if question.get("text", "").strip() else MATERIAL_NO_QUESTION,
            "acceptable_answers": {"note": texts.reference_note,
                                   **{key: copy.deepcopy(rules.get(key, [])) for key in REFERENCE_KEYS}},
            "model_utterances": candidate_segments(events, received_t, next_user_start),
            "operation_progress_at_ask": operation_progress(events, received_t, phases, texts.progress_note),
            "timing": {"heard_s": received_t, "sent_s": sent_t, "deadline_s": deadline_s, "span_s": span_s}}
