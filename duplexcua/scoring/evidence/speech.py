"""What the agent stack received of the user's speech, and what the user could hear of the agent.

These readers use the adapter-neutral facts of the trace: ``received`` marks on input
events (which utterances had reached the model at that point), ``heard`` segments on
agent speech (what was audibly played, and from when), and the playback log
(``agent_audio_start`` / ``agent_audio_end``).
"""
from __future__ import annotations

from typing import Any, Sequence

from ...api import CAP_INPUT_RECEIPTS, CAP_PLAYBACK, Event
from ...trace import Trace

# Audio items played back to back (the next starts within this gap) are one continuous speech.
PLAYBACK_GAP_S = 0.05
HEARD_CARRIERS = ("agent_speech", "agent_audio_start")


def receipt_index(trace: Trace, utt_id: str, part: str) -> int | None:
    """Index of the event at which ``utt_id`` reached the model: ``part`` is ``first`` or ``complete``.

    ``first``: some non-empty piece of the utterance had been received. ``complete``: all of
    it had. None when the adapter reports no receipts or the utterance never got that far.
    """
    if not trace.has(CAP_INPUT_RECEIPTS):
        return None
    for index, e in enumerate(trace.events):
        if utt_id in (e.get("received") or {}).get(part, ()):
            return index
    return None


def response_starts(events: Sequence[Event]) -> dict[Any, int]:
    """``{response_id: index of its response_start}`` (the last one if an id repeats)."""
    return {e.get("response_id"): i for i, e in enumerate(events)
            if e["kind"] == "response_start" and e.get("response_id") is not None}


def heard_segments(events: Sequence[Event]) -> list[tuple[float, str | None, Any]]:
    """``(start time, played text or None, response_id)`` of every speech segment the user could hear.

    The text is None when what was actually played cannot be established.
    """
    return [(e["heard"]["t"], e["heard"]["text"], e.get("response_id")) for e in events
            if e["kind"] in HEARD_CARRIERS and "heard" in e]


def playback_items(trace: Trace, events: Sequence[Event] | None = None):
    """``[(agent_audio_start, its agent_audio_end or None)]``, or None when playback is not logged."""
    if not trace.has(CAP_PLAYBACK):
        return None
    events = trace.events if events is None else events
    ends = {e.get("item_id"): e for e in events if e["kind"] == "agent_audio_end"}
    return [(e, ends.get(e.get("item_id"))) for e in events if e["kind"] == "agent_audio_start"]


def speech_stop_after(onset: float | None, playback: Sequence[tuple[Event, Event | None]],
                      unavailable: str | None) -> float | None:
    """Seconds from the user's speech onset until the agent speech playing at that moment stopped.

    Follows items played back to back. None when nothing was playing at the onset, when
    the end of the playback is not logged, or when ``unavailable`` names another reason.
    """
    first = None if onset is None else next(
        (k for k, (start, end) in enumerate(playback) if start["t"] <= onset and (end is None or end["t"] > onset)),
        None)
    last = first
    while (last is not None and playback[last][1] is not None and last + 1 < len(playback)
           and playback[last + 1][0]["t"] - playback[last][1]["t"] <= PLAYBACK_GAP_S):
        last += 1
    end = playback[last][1] if last is not None else None
    if unavailable or end is None or onset is None:
        return None
    return round(max(0, end["t"] - onset), 3)
