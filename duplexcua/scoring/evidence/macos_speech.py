"""What the agent audibly said in a macOS trial.

An agent's transcript is not evidence that the user heard it: playback may have been interrupted or never
started. The *speech projection* replaces the transcript events of a trace (``agent_speech``) by one event per
played audio item that carries only the text proven to have played, placed at the start of its playback::

    {"kind": "agent_speech", "source": "say", "channel": "voice", "response_id", "item_id", "text", "t",
     "timing_unknown": false, "played_partial": bool}

Evidence for the played text of an item, in order of preference: an ``agent_speech_played`` event for the item;
one for its response (cumulative text, from which the earlier items of the response are removed); the
``played_text`` / ``kept_text`` of its ``agent_audio_end``; the full transcript when playback ran to the end
uninterrupted. An item without such evidence is not projected, and the projection is flagged *uncertain* unless
the item provably played nothing.
"""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

Event = Mapping[str, Any]
SPOKEN_SOURCE = "say"
# Played and received durations within this many milliseconds mean the item played to its end.
FULL_PLAYBACK_SLACK_MS = 20


def _number(value: Any) -> bool:
    return isinstance(value, (int, float))


def _played_piece(piece: Any, earlier: Sequence[Any], sources: Iterable[Any]) -> str | None:
    """The part of a cumulative ``source`` text that belongs to one item, given the items before it."""
    if any(text is None for text in earlier):
        return None
    prefix = "".join(earlier)
    for source in sources:
        if not isinstance(source, str) or not source.startswith(prefix):
            continue
        rest = source[len(prefix):]
        if piece is None or piece.startswith(rest):
            return rest
        if rest.startswith(piece):
            return piece
    return None


def _projected_items(events: Sequence[Event]) -> tuple[dict[int, dict[str, Any]], bool]:
    """``{index of the playback start: projected event}`` and whether some played text is unknown."""
    starts = {(e.get("response_id"), e.get("item_id")): (i, e) for i, e in enumerate(events)
              if e.get("kind") == "agent_audio_start" and e.get("item_id")}
    ends = {(e.get("response_id"), e.get("item_id")): (i, e) for i, e in enumerate(events)
            if e.get("kind") == "agent_audio_end" and e.get("item_id")}
    played = {e.get("item_id"): e.get("played_text") for e in events
              if e.get("kind") == "agent_speech_played" and e.get("item_id")}
    items_of: dict[Any, list] = {}
    for key in starts:
        items_of.setdefault(key[0], []).append(key)

    def earlier_transcripts(key: tuple) -> list:
        items = items_of[key[0]]
        return [(ends.get(previous) or (None, {}))[1].get("transcript") for previous in items[:items.index(key)]]

    projected: dict[int, dict[str, Any]] = {}
    uncertain = False
    for key, (index, start) in starts.items():
        response_id, item_id = key
        end_at = ends.get(key)
        end: Event = end_at[1] if end_at and end_at[0] > index else {}
        played_ms = end.get("played_ms")
        if end.get("interrupted") is True and _number(played_ms) and played_ms <= 0:
            continue
        transcript = end.get("transcript")
        full = (_number(end.get("received_ms")) and _number(played_ms)
                and played_ms + FULL_PLAYBACK_SLACK_MS >= end["received_ms"])
        if item_id in played:
            text = played[item_id]
        elif response_id in played:
            text = _played_piece(transcript, earlier_transcripts(key), (played[response_id],))
        elif isinstance(end.get("played_text"), str) or isinstance(end.get("kept_text"), str):
            source = end["played_text"] if isinstance(end.get("played_text"), str) else end["kept_text"]
            earlier = earlier_transcripts(key)
            prefix = "".join(earlier) if all(isinstance(t, str) for t in earlier) else None
            text = _played_piece(transcript, earlier, (source,)) if prefix and source.startswith(prefix) else source
        elif full and played_ms > 0 and end.get("interrupted") is False and end.get("timing_unknown") is not True:
            text = transcript
        else:
            text = None
        if not isinstance(text, str):
            if not (_number(played_ms) and played_ms <= 0):
                uncertain = True
            continue
        if not text.strip():
            continue
        if not _number(start.get("t")):
            uncertain = True
            continue
        projected[index] = {"kind": "agent_speech", "source": SPOKEN_SOURCE, "channel": "voice",
                            "response_id": response_id, "item_id": item_id, "text": text, "t": start["t"],
                            "timing_unknown": False,
                            "played_partial": end.get("interrupted") is True or not full or text != transcript}
    return projected, uncertain


def speech_projection(events: Sequence[Event]) -> tuple[list[Event], bool]:
    """The trace with transcripts replaced by played speech, and whether some played text could not be told.

    Every ``agent_speech`` event is dropped; each audio item with known played text contributes one event
    (module docstring) right after its ``agent_audio_start``. All other events keep their order.
    """
    projected, uncertain = _projected_items(events)
    out: list[Event] = []
    for index, event in enumerate(events):
        if event.get("kind") == "agent_speech":
            continue
        out.append(event)
        if index in projected:
            out.append(projected[index])
    return out, uncertain


def speech_rows(projected: Sequence[Event]) -> list[dict[str, Any]]:
    """Non-empty speech of a projected trace in time order: ``{"t", "text", "source", "timing_unknown"}``."""
    rows = []
    for event in sorted(projected, key=lambda e: e.get("t", 0)):
        if event.get("kind") != "agent_speech":
            continue
        text = event.get("text")
        if isinstance(text, str) and text.strip():
            rows.append({"t": event["t"], "text": text, "source": event.get("source"),
                         "timing_unknown": bool(event.get("timing_unknown"))})
    return rows


def spoken_reply(projected: Sequence[Event]) -> str:
    """Everything the agent said aloud, one line per played item, in time order."""
    return "\n".join(event["text"].strip() for event in sorted(projected, key=lambda e: e.get("t", 0))
                     if event.get("kind") == "agent_speech" and event.get("source") == SPOKEN_SOURCE
                     and isinstance(event.get("text"), str) and event["text"].strip())


def unattributed_segments(events: Sequence[Event]) -> dict[str, Any]:
    """Playback spans whose played text is unknown: ``{"count", "segments": [{start_t, end_t, response_id,
    item_id}]}``, ordered by start."""
    starts = {(e.get("response_id"), e.get("item_id")): e for e in events
              if e.get("kind") == "agent_audio_start" and e.get("item_id")}
    ends = {(e.get("response_id"), e.get("item_id")): e for e in events
            if e.get("kind") == "agent_audio_end" and e.get("item_id")}
    projected, _ = speech_projection(events)
    accepted = {(e.get("response_id"), e.get("item_id")) for e in projected
                if e.get("kind") == "agent_speech" and e.get("source") == SPOKEN_SOURCE
                and e.get("channel") == "voice"}
    segments = [{"start_t": start.get("t"), "end_t": ends.get(key, {}).get("t"),
                 "response_id": key[0], "item_id": key[1]}
                for key, start in starts.items() if key not in accepted]
    segments.sort(key=lambda row: (row["start_t"] is None, row["start_t"] or 0,
                                   str(row["response_id"]), str(row["item_id"])))
    return {"count": len(segments), "segments": segments}


def partial_segments(events: Sequence[Event]) -> list[dict[str, Any]]:
    """Projected speech that is only part of its item's transcript."""
    projected, _ = speech_projection(events)
    return [{"response_id": e.get("response_id"), "item_id": e.get("item_id"), "start_t": e.get("t"),
             "text": e.get("text")} for e in projected if e.get("played_partial")]
