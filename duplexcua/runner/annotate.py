"""Facts added to a trace when the trial is over: input receipts and heard speech.

Both need hindsight. Whether an utterance was received *in full* at a speech-stop event is known only once no
later speech segment overlaps it, and what the user heard of a spoken item is known only when its playback
ended. The runner therefore writes events as they happen and annotates them once at the end; event positions do
not change.

Input receipts (sessions with server turn detection). A speech segment is the interval between a
``vad_speech_started`` and the ``vad_speech_stopped`` of the same item, in input-stream time; it is received at
its stop event. A segment belongs to every utterance whose voiced interval it overlaps. An utterance is
``first`` received at the stop of its earliest segment and ``complete`` at the stop of its last one, provided
every one of its segments was stopped.

Sessions that find the user's turns themselves receive a segment at the event that put it into the model's
context (``input_transcript``, or ``input_received`` when the model is given the audio); a segment whose
transcript is empty is received by nobody.

Sessions whose turn taking shows only in the input transcript mark a user turn with two ``input_transcript``
events, ``turn: "started"`` and ``turn: "completed"``. The turn is the interval between them, each shifted back
by the event's ``lag_s`` (how long the transcription trails the audio); it is received at its completion.

Heard speech (sessions whose transcript arrives with the item). ``agent_speech.heard`` is the playback start
and the text, the text only when the item played to its end.
"""
from __future__ import annotations

from typing import Any, Mapping

from duplexcua.api import SessionInfo

_NEVER = float("inf")


def _utterances(events: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Voiced interval ``on`` .. ``off`` of every utterance, in trace order."""
    out: dict[str, dict[str, float]] = {}
    for e in events:
        if e["kind"] == "utterance_start":
            u = out.setdefault(e["utt_id"], {})
            u["on"] = round(e["clip_start_t"] + e["speech_onset_s"], 3)
            u["fallback"] = round(e["scheduled_t"] + e["duration_s"], 3)
        elif e["kind"] == "utterance_end":
            out.setdefault(e["utt_id"], {})["off"] = e["scheduled_t"]
    return out


def _usable_offset(ms: Any) -> bool:
    return type(ms) in (int, float) and 0 <= ms < _NEVER


def input_receipts(events: list[dict[str, Any]], committed: bool = False,
                   strict_offsets: bool = False) -> dict[int, dict[str, list[str]]]:
    """``{event index: {"first": [utt ids], "complete": [utt ids]}}`` (module docstring). ``committed``: a
    segment is received at the event that put it into the model's context, not at its stop event.
    ``strict_offsets``: the stream offsets are the only evidence of a segment (a session whose server reports
    activity instead of items): a start without a usable offset opens no segment, and only a stop with a later
    offset delivers it."""
    utterances = _utterances(events)
    segments: dict[Any, dict[str, Any]] = {}
    for index, e in enumerate(events):
        if strict_offsets and e["kind"] == "vad_speech_started" and not _usable_offset(e.get("audio_start_ms")):
            continue
        if (strict_offsets and e["kind"] == "vad_speech_stopped" and e.get("item_id") in segments and not (
                _usable_offset(e.get("audio_end_ms")) and e["audio_end_ms"] / 1000 > segments[e["item_id"]]["a"])):
            continue  # the segment stays open-ended and undelivered
        if e["kind"] == "vad_speech_started":
            ms = e.get("audio_start_ms")
            segments[e.get("item_id")] = {"a": None if ms is None else ms / 1000, "b": None, "stop": _NEVER,
                                          "started": e.get("utt_ids") or [], "members": None, "empty": False}
        elif e["kind"] == "vad_speech_stopped" and e.get("item_id") in segments:
            ms = e.get("audio_end_ms")
            segments[e["item_id"]].update(b=None if ms is None else ms / 1000)
            if not committed:
                segments[e["item_id"]].update(stop=index)
        elif (committed and e.get("item_id") in segments and not e.get("diagnostic")
              and e["kind"] in ("input_transcript", "input_received")):
            members = e.get("utt_ids")
            segments[e["item_id"]].update(
                stop=index, members=members if isinstance(members, list) else None,
                empty=e["kind"] == "input_transcript" and not (e.get("text") or "").strip())
    marks: dict[int, dict[str, list[str]]] = {}
    for utt_id, u in utterances.items():
        off = u.get("off", u.get("fallback"))
        mine = []
        for s in segments.values():
            if s["members"] is not None:
                member = utt_id in s["members"]
            elif s["a"] is None or u.get("on") is None or off is None:
                member = utt_id in s["started"]
            else:
                member = max(s["a"], u["on"]) < min(_NEVER if s["b"] is None else s["b"], off)
            if member:
                mine.append(s)
        received = [s["stop"] for s in mine if s["stop"] != _NEVER and not s["empty"]]
        if not received:
            continue
        marks.setdefault(min(received), {"first": [], "complete": []})["first"].append(utt_id)
        if all(s["stop"] != _NEVER for s in mine):
            marks.setdefault(max(s["stop"] for s in mine), {"first": [], "complete": []})["complete"].append(utt_id)
    return marks


def transcript_turn_receipts(events: list[dict[str, Any]]) -> dict[int, dict[str, list[str]]]:
    """Input receipts from transcript turns (module docstring), in the form of :func:`input_receipts`."""
    utterances = _utterances(events)
    turns: dict[Any, dict[str, Any]] = {}
    for index, e in enumerate(events):
        if e["kind"] != "input_transcript" or e.get("turn") not in ("started", "completed"):
            continue
        turn = turns.setdefault(e.get("item_id"), {"a": None, "b": None, "stop": _NEVER})
        moment = round(e["t"] - (e.get("lag_s") or 0.0), 3)
        if e["turn"] == "started" and turn["a"] is None:
            turn["a"] = moment
        elif e["turn"] == "completed" and turn["stop"] == _NEVER:
            turn["b"], turn["stop"] = moment, index
    marks: dict[int, dict[str, list[str]]] = {}
    for utt_id, u in utterances.items():
        off = u.get("off", u.get("fallback"))
        if u.get("on") is None or off is None:
            continue
        stops = [s["stop"] for s in turns.values() if s["a"] is not None
                 and max(s["a"], u["on"]) < min(_NEVER if s["b"] is None else s["b"], off)]
        received = [x for x in stops if x != _NEVER]
        if not received:
            continue
        marks.setdefault(min(received), {"first": [], "complete": []})["first"].append(utt_id)
        if len(received) == len(stops):
            marks.setdefault(max(received), {"first": [], "complete": []})["complete"].append(utt_id)
    return marks


def heard_speech(events: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """``{index of an agent_speech event: {"t": playback start, "text": played text or None}}``."""
    starts: dict[Any, Mapping] = {}
    ends: dict[Any, Mapping] = {}
    for e in events:
        if e["kind"] == "agent_audio_start":
            starts.setdefault(e.get("item_id"), e)
        elif e["kind"] == "agent_audio_end":
            ends.setdefault(e.get("item_id"), e)
    played = {e.get("item_id"): e for e in reversed(events) if e["kind"] == "agent_speech_played"}
    out = {}
    for index, e in enumerate(events):
        if e["kind"] != "agent_speech":
            continue
        t = e.get("audio_start_t")
        if t is None:
            t = (starts.get(e.get("item_id")) or {}).get("t")
        if t is None:
            continue
        if e.get("item_id") in played:  # the session reported what was played of this speech
            out[index] = {"t": t, "text": played[e.get("item_id")].get("played_text")}
            continue
        finished = (ends.get(e.get("item_id")) or {}).get("reason") == "finished"
        out[index] = {"t": t, "text": e["text"] if finished else None}
    return out


def heard_items(events: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """``{index of an agent_audio_start event: {"t": its time, "text": the part of the item that played}}``, for
    replies spoken as several audio items."""
    ends: dict[Any, Mapping] = {}
    for e in events:
        if e["kind"] == "agent_audio_end":
            ends.setdefault(e.get("item_id"), e)
    return {index: {"t": e["t"], "text": (ends.get(e.get("item_id")) or {}).get("played_text")}
            for index, e in enumerate(events) if e["kind"] == "agent_audio_start"}


def anchored_receipts(events: list[dict[str, Any]]) -> dict[int, dict[str, list[str]]]:
    """Input receipts of a session that reports the user's speech only as transcript segments on its own clock.

    Such a session gives every ``input_transcript`` event the id of its segment (``item_id``), positions in
    milliseconds and the name of the ``anchor`` they count from; the anchor's trial time is in the session's
    ``anchor`` event. A segment spans from its first fragment's start to its last fragment's end and is received
    at its last fragment; it belongs to every utterance whose voiced interval it overlaps. An utterance is
    ``first`` received at the earliest of its segments that has text, and ``complete`` at its last segment.
    A session whose model is given the audio itself marks its events ``blank_counts``: a segment then counts
    as received whatever its transcript says.
    """
    anchors = {e["anchor"]: e["anchor_t"] for e in events
               if e["kind"].startswith("x.") and e["kind"].endswith(".anchor") and "anchor_t" in e}
    segments: dict[Any, dict[str, Any]] = {}
    for index, e in enumerate(events):
        if e["kind"] != "input_transcript" or e.get("anchor") not in anchors:
            continue
        zero = anchors[e["anchor"]]
        s = segments.setdefault(e.get("item_id"), {"a": round(zero + e["start_ms"] / 1000, 3), "text": False})
        counts = bool(e.get("blank_counts")) or bool((e.get("text") or "").strip())
        s.update(b=round(zero + e["end_ms"] / 1000, 3), stop=index, text=s["text"] or counts)
    marks: dict[int, dict[str, list[str]]] = {}
    for utt_id, u in _utterances(events).items():
        off = u.get("off", u.get("fallback"))
        if u.get("on") is None or off is None:
            continue
        mine = [s for s in segments.values() if s["b"] > s["a"] and max(s["a"], u["on"]) < min(s["b"], off)]
        with_text = [s["stop"] for s in mine if s["text"]]
        if not with_text:
            continue
        marks.setdefault(min(with_text), {"first": [], "complete": []})["first"].append(utt_id)
        marks.setdefault(max(s["stop"] for s in mine), {"first": [], "complete": []})["complete"].append(utt_id)
    return marks


def heard_played(events: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """``{index of an agent_speech event: {"t": playback start, "text": played text}}`` for sessions whose
    transcript is attributed after playback: the text is that of the item's ``agent_speech_played``."""
    played: dict[Any, Mapping] = {}
    for e in events:
        if e["kind"] == "agent_speech_played":
            played.setdefault(e.get("item_id"), e)
    return {index: {"t": e["audio_start_t"], "text": played[e.get("item_id")].get("played_text")}
            for index, e in enumerate(events)
            if e["kind"] == "agent_speech" and e.get("audio_start_t") is not None and e.get("item_id") in played}


def annotate(events: list[dict[str, Any]], info: SessionInfo) -> list[dict[str, Any]]:
    """The events with ``received`` and ``heard`` added, for the session kinds described in the module
    docstring; other sessions' events are returned unchanged."""
    out = [dict(e) for e in events]
    if info.turn_detection in ("server", "client"):
        for index, mark in input_receipts(events, committed=info.turn_detection == "client",
                                          strict_offsets=info.interruption == "server").items():
            out[index]["received"] = mark
    elif info.turn_detection == "transcript":
        for index, mark in {**anchored_receipts(events), **transcript_turn_receipts(events)}.items():
            out[index]["received"] = mark
    if info.output_items == "chunks":
        for index, heard in heard_items(events).items():
            out[index]["heard"] = heard
    elif info.speech_text == "with_item":
        for index, heard in heard_speech(events).items():
            out[index]["heard"] = heard
    elif info.speech_text == "at_end":
        for index, heard in heard_played(events).items():
            out[index]["heard"] = heard
    return out
