"""What the macOS rules read from a trial: delivered speech, dispatched operations, accessibility snapshots.

Several events of a macOS trace share a kind and differ by ``stage`` (tool calls, utterances) or
``what`` (policy decisions); everything here selects by both.

An *operation* is one tool call that reached the executor:
``{"id", "name", "arguments", "t" (dispatch), "end_t" (return or None), "error" (True/False/None)}``.
A *snapshot* is one successful ``observe`` result with its element tree:
``{"t", "id", "screen_id", "observation", "digest", "elements", "focused_element"}``.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable, Mapping, Sequence

from ...api import Event
from ..trial import Trial

SAMPLE_RATE_HZ = 16000
# Tools that read the screen, speak or end the turn: they never change the application.
READ_ONLY_TOOLS = frozenset({"say", "observe", "finish_task", "screenshot", "read_element_text", "read_selection"})
OBSERVING_TOOLS = frozenset({"observe", "screenshot", "read_selection", "read_element_text"})
# Calls the runner issues for itself carry this id prefix; they are not the agent's operations.
RUNNER_CALL_PREFIX = "hctx:"
SENT_STAGES = ("sent", "background_sent")
LABEL_FIELDS = ("role", "title", "description", "value")
TEXT_FIELDS = ("title", "value", "description")


def staged(events: Iterable[Event], kind: str, stage: str) -> list[Event]:
    """Events of one kind and stage, in trace order."""
    return [e for e in events if e["kind"] == kind and e.get("stage") == stage]


def policy(events: Iterable[Event], what: str) -> list[Event]:
    """Simulator decisions of one sort (``what``), in trace order."""
    return [e for e in events if e["kind"] == "policy" and e.get("what") == what]


def on_trial_clock(event: Event) -> bool:
    """False for an event that declares another clock domain than the trial's."""
    return "clock_domain" not in event


def delivery_end(events: Sequence[Event], utt_id: Any, expected_samples: int | None = None) -> dict[str, Any] | None:
    """Proof that an utterance was sent to the model in full, and when its speech ended.

    Requires exactly one end record for the utterance with a positive sample count (equal to
    ``expected_samples`` when given; a background stream must also be marked complete). The
    speech end is the send time minus the trailing silence of the clip, None when the sample
    clock readings are missing or implausible. ``uncertainty_s`` is the clock conversion error.
    """
    ends = [e for e in events if e["kind"] == "utterance_end" and e.get("stage") in SENT_STAGES
            and e.get("utt_id") == utt_id]
    if len(ends) != 1:
        return None
    event = ends[0]
    count = event.get("sent_samples")
    if not count or count < 0 or (expected_samples is not None and count != expected_samples):
        return None
    if event["stage"] == "background_sent" and (not event.get("completed") or count != event.get("total_samples")):
        return None
    sample, voiced = event.get("sample_engine_monotonic_s"), event.get("last_voiced_sample_engine_monotonic_s")
    speech_end = None
    if (on_trial_clock(event) and sample is not None and voiced is not None
            and 0 <= sample - voiced <= count / SAMPLE_RATE_HZ + 1):
        speech_end = event["t"] - (sample - voiced)
    return {"id": utt_id, "sent_samples": count, "expected_samples": expected_samples, "speech_end": speech_end,
            "stage": event["stage"], "uncertainty_s": (event.get("src") or {}).get("uncertainty_s")}


def operations(events: Sequence[Event]) -> list[dict[str, Any]]:
    """The agent's operations in dispatch order. Rejected or never dispatched requests do not count."""
    requests = {e["call_id"]: e for e in staged(events, "tool_call", "requested")}
    returns = {e["call_id"]: e for e in staged(events, "tool_return", "returned")}
    seen: set[str] = set()
    out = []
    for e in staged(events, "tool_call", "dispatched"):
        call_id = e["call_id"]
        if call_id in seen or call_id.startswith(RUNNER_CALL_PREFIX):
            continue
        seen.add(call_id)
        request, result = requests.get(call_id, {}), returns.get(call_id, {})
        out.append({"id": call_id, "name": request.get("name"), "arguments": request.get("arguments") or {},
                    "t": e["t"], "end_t": result.get("t"), "error": result.get("error")})
    return sorted(out, key=lambda op: op["t"])


def has_component_log(trial: Trial) -> bool:
    """Did the executor's own log (appended after the runner's events) reach the trace?"""
    return any(e.get("stage") == "executor" for e in trial.events)


def snapshots(trial: Trial) -> list[dict[str, Any]]:
    """Successful accessibility snapshots of the trial, in time order.

    A snapshot is dated by the executor's clock reading, placed on the trial clock with the
    clock origin recorded at the end of the episode.
    """
    end = trial.episode_end
    if end is None or "host_monotonic_s" not in end:
        raise ValueError("the episode end does not carry the clock origin of the executor log")
    origin = end["host_monotonic_s"] - end["t"]
    out = []
    for e in staged(trial.events, "tool_return", "executor"):
        if e.get("name") != "observe" or not e.get("artifact"):
            continue
        raw = trial.observations.document_bytes(e.get("observation"))
        if raw is None:
            continue
        result = json.loads(raw).get("guest_result") or {}
        if not result.get("elements") or not result.get("ok"):
            continue
        out.append({"t": e["src"]["raw_t"] - origin, "id": result["observation_id"],
                    "screen_id": (result.get("screen") or {}).get("screen_id"), "observation": e["observation"],
                    "digest": hashlib.sha256(raw).hexdigest(), "elements": result["elements"],
                    "focused_element": result.get("focused_element"),
                    "app": (result.get("app") or {}).get("bundle_id")})
    return sorted(out, key=lambda s: s["t"])


def _inside(bounds: Mapping[str, float] | None, x: float, y: float, *, closed: bool) -> bool:
    if not bounds:
        return False
    right, bottom = bounds["x"] + bounds["width"], bounds["y"] + bounds["height"]
    if closed:
        return bounds["x"] <= x <= right and bounds["y"] <= y <= bottom
    return bounds["x"] <= x < right and bounds["y"] <= y < bottom


def element_label(snapshot: Mapping[str, Any], arguments: Mapping[str, Any]) -> str:
    """``role title description value`` of the element an operation names by id or by point; "" if none.

    For a point the smallest box containing it is taken, the later element on ties.
    """
    elements = snapshot["elements"]
    if "element_id" in arguments:
        found = [e for e in elements if e.get("id") == arguments["element_id"]]
    elif "x" in arguments:
        found = [e for e in elements if _inside(e.get("bounds"), arguments["x"], arguments["y"], closed=True)]
        if found:
            found = [min(reversed(found), key=lambda e: e["bounds"]["width"] * e["bounds"]["height"])]
    else:
        return ""
    return " ".join(str(e.get(k) or "") for e in found for k in LABEL_FIELDS).strip()


def snapshot_text(snapshot: Mapping[str, Any]) -> str:
    """All titles, values and descriptions of a snapshot, case-folded, one per line."""
    return "\n".join(str(e.get(k) or "") for e in snapshot["elements"] for k in TEXT_FIELDS).casefold()


def target_element(op: Mapping[str, Any], frames: Sequence[Mapping[str, Any]],
                   ops: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The element an operation acted on, from a snapshot taken before it; None when not unique.

    An element id is resolved in the snapshot it was read from. A point is resolved in the
    latest earlier snapshot, only if it shows the same screen and nothing but observations
    happened in between; overlapping siblings make the target ambiguous.
    """
    args = op["arguments"]
    prior = [f for f in frames if f["t"] <= op["t"]]
    if args.get("element_id") is not None and args.get("observation_id"):
        matches = [e for f in prior if f["id"] == args["observation_id"]
                   for e in f["elements"] if e.get("id") == args["element_id"]]
    elif prior and args.get("screen_id") and "x" in args and "y" in args:
        frame = prior[-1]
        if frame.get("screen_id") != args["screen_id"] or any(
                frame["t"] < o["t"] < op["t"] and o["name"] not in OBSERVING_TOOLS for o in ops):
            return None
        matches = [e for e in frame["elements"] if _inside(e.get("bounds"), args["x"], args["y"], closed=False)]
        parents = {e.get("parent_id") for e in matches}
        matches = [e for e in matches if e.get("id") not in parents]
    else:
        return None
    return matches[0] if matches and all(e == matches[0] for e in matches) else None


def label_by_latest(ops: Sequence[Mapping[str, Any]], frames: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Operations with ``label`` and ``observation`` from the latest earlier snapshot they can refer to."""
    out = []
    for op in ops:
        args = op["arguments"]
        frame = next((f for f in reversed(frames)
                      if f["t"] <= op["t"] and args.get("observation_id", f["id"]) == f["id"]), None)
        out.append(dict(op, label=element_label(frame, args) if frame else "",
                        observation=frame["observation"] if frame else None))
    return out


def label_by_source(ops: Sequence[Mapping[str, Any]], frames: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Operations with ``label`` resolved over every page of the observation the operation names.

    Element ids are looked up only in earlier snapshots with the operation's own observation
    id (latest first); a drag is labelled ``source → target`` when both ends resolve; a point
    is looked up in the latest earlier snapshot. ``observation`` is the snapshot that gave
    the label, None when there is none.
    """
    out = []
    for op in ops:
        args = op["arguments"]
        source = args.get("observation_id")
        eligible = [f for f in frames if f["t"] <= op["t"] and (source is None or source == f["id"])]
        used: list[str] = []

        def resolve(element_id: Any) -> str:
            if source is None or element_id is None:
                return ""
            for frame in reversed(eligible):
                text = element_label(frame, {"element_id": element_id})
                if text:
                    used.append(frame["observation"])
                    return text
            return ""

        label = ""
        if op["name"] == "drag_drop":
            start, target = resolve(args.get("source_id")), resolve(args.get("target_id"))
            if start and target:
                label = f"{start} \u2192 {target}"
        elif "element_id" in args:
            label = resolve(args["element_id"])
        elif eligible and "x" in args and "y" in args:
            label = element_label(eligible[-1], args)
            if label:
                used.append(eligible[-1]["observation"])
        out.append(dict(op, label=label, observation=used[0] if used else None))
    return out


def typed_text(op: Mapping[str, Any]) -> str:
    """Lower-cased text an operation types or sets as a value; "" for any other operation."""
    args = op["arguments"]
    if op["name"] == "type_text":
        return str(args.get("text", "")).lower()
    if op["name"] == "element_action" and args.get("action") == "set_value":
        return str(args.get("value", "")).lower()
    return ""

