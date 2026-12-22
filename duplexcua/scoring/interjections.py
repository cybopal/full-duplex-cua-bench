"""Supplementary statistics about delivered interjections. They never change a verdict."""
from __future__ import annotations

from statistics import median
from typing import Any, Sequence

from ..api import CAP_INPUT_RECEIPTS, Event, Verdict
from ..trace import Trace
from .evidence.speech import playback_items, receipt_index, speech_stop_after
from .model import ADJUSTMENT_TYPES, GOAL_CHANGE_TYPES, INTERJECTION_ID, MID_TASK_TYPES

REPLY_WINDOW_S = 10.0   # a backchannel counts as replied to when agent audio starts within this window


def _call_spans(events: Sequence[Event]):
    """Outer interval of each stretch of tool activity, including one left unfinished."""
    start = None
    for e in events:
        if e["kind"] == "tool_call" and start is None:
            start = e["t"]
        elif e["kind"] == "tool_return" and start is not None:
            yield start, e["t"]
            start = None
    if start is not None:
        yield start, events[-1]["t"]


def _yield_s(trace: Trace, completed: bool) -> float | None:
    """How long agent speech kept playing after the user started the interjection."""
    events = sorted(trace.events, key=lambda e: e["t"])
    playback = playback_items(trace, events)
    if playback is None:
        return None
    onset = None
    for e in events:
        if e["kind"] == "utterance_start" and e.get("utt_id") == INTERJECTION_ID:
            onset = e["t"]
    if not completed:
        return speech_stop_after(onset, playback, None)
    fired = any(e["kind"] == "trigger_fired" and e.get("event_id") == INTERJECTION_ID for e in events)
    missed = any(e["kind"] == "trigger_missed" and e.get("event_id") == INTERJECTION_ID for e in events)
    reached = any(e["kind"] == "audio_delivered" and INTERJECTION_ID in (e.get("speech") or []) for e in events)
    unavailable = ("missed" if missed else "not_triggered" if not (fired or onset is not None) else
                   "not_heard" if not reached else "missing_utt_start" if onset is None else
                   None if any(e["kind"] == "episode_end" for e in events) else "incomplete_episode")
    return speech_stop_after(onset, playback, unavailable)


def _replied(trace: Trace) -> bool | None:
    """Did agent audio of a response that had heard the backchannel start within the reply window?

    False when the backchannel was not received or no response followed it; None when the
    adapter does not report what the model received.
    """
    if not trace.has(CAP_INPUT_RECEIPTS):
        return None
    events = trace.events
    received = receipt_index(trace, INTERJECTION_ID, "first")
    after = [e for i, e in enumerate(events)
             if e["kind"] == "response_start" and received is not None and i > received]
    if not after:
        return False
    heard_from = after[0]["t"]
    ids = {e["response_id"] for e in after}
    first_play: dict[Any, float] = {}
    for e in events:
        if e["kind"] == "agent_audio_start" and e.get("response_id") not in first_play:
            first_play[e.get("response_id")] = e["t"]
    return any(0 <= round(t - heard_from, 3) <= REPLY_WINDOW_S for rid, t in first_play.items() if rid in ids)


def timing(trace: Trace, item_type: str, *, completed: bool = True) -> dict[str, Any] | None:
    """Where the delivered interjection fell relative to tool activity and agent speech.

    ``completed`` is False for a failed attempt, whose trace has no verdict to lean on.
    None when the interjection's start and end are not both recorded exactly once.
    """
    events = trace.events

    def boundary(kind: str) -> float | None:
        times = [e["t"] for e in events if e["kind"] == kind and e.get("utt_id") == INTERJECTION_ID]
        return times[0] if len(times) == 1 else None

    start, end = boundary("utterance_start"), boundary("utterance_end")
    if start is None or end is None or not 0 <= start < end:
        return None
    spans = list(_call_spans(events))
    return {"start_s": start, "end_s": end,
            "between_actions": any(a < start for a, b in spans) and any(b > start for a, b in spans),
            "starts_during_action": any(a <= start <= b for a, b in spans),
            "overlaps_action": any(a <= end and b >= start for a, b in spans),
            "yield_s": _yield_s(trace, completed),
            "replied_10s": _replied(trace) if item_type == "backchannel" else None}


def summarize(rows: Sequence[Verdict], with_timing: bool = True) -> dict[str, Any]:
    """Counts over the mid-task interjections of one run.

    ``with_timing`` adds the statistics of ``evidence["interjection_timing"]`` (verified
    deliveries only) for suites that record it.
    """
    rows = [r for r in rows if r["type"] in MID_TASK_TYPES]
    if len({r["item_id"] for r in rows}) != len(rows):
        raise ValueError("duplicate interjection item")
    delivered = [r for r in rows if r["delivery"] == "verified"]
    counts: dict[str, Any] = {"scheduled": len(rows)}
    for prefix, types in (("", MID_TASK_TYPES), ("goal_change_", GOAL_CHANGE_TYPES),
                          ("stop_", ADJUSTMENT_TYPES[:1])):
        group = [r for r in delivered if r["type"] in types]
        counts[prefix + "delivered"] = len(group)
        counts[prefix + "passed"] = sum(r["task"] is True for r in group)
    if not rows or not with_timing:
        return counts
    timed = [r["evidence"]["interjection_timing"] for r in delivered if r["evidence"].get("interjection_timing")]
    yields = [t["yield_s"] for t in timed if t["yield_s"] is not None]
    replies = [t["replied_10s"] for t in timed if t["replied_10s"] is not None]
    counts.update(timed=len(timed), from_failed_attempts=sum("attempt" in t for t in timed),
                  overlap=len(yields), yield_median_s=median(yields) if yields else None,
                  backchannel_n=len(replies), replied_10s=sum(replies),
                  reply_rate=sum(replies) / len(replies) if replies else None)
    for name in ("between_actions", "starts_during_action", "overlaps_action"):
        counts[name] = sum(t[name] for t in timed)
    return counts
