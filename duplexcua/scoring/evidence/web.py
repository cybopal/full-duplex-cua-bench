"""Web suite evidence: was each utterance delivered, where does speech end, which calls did the agent issue.

Delivery is proven from transport records only. A streaming adapter writes an
``audio_delivered`` event after handing audio to the model: every second, when the
set of voices in the stream changes, and when an utterance has been sent completely.
``unit + 1`` is the end of the sent chunk on the input sample clock. No model turn,
speech detection, transcript or response timestamp is consulted.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict, deque
from typing import Any, Mapping, Sequence

from ...api import Event, ItemCard
from ..model import INTERJECTION_ID, is_number

FRAME_WIDTHS_S = (0.02, 0.1)      # known stream frame sizes
CLOCK_TOLERANCE_S = 0.001
MAX_MARKER_GAP_S = 1.001          # sender markers are at most one second apart
# Voices of the benchmark's own libraries; only their clips have word alignments.
LIBRARY_VOICE = re.compile(r"(en|zh)_(v[1-6]|h\d+)(_human)?")
OPENING_STATUS_ORDER = ("unverified", "missed", "verified")   # the worst opening segment decides


def utterance_delivery(utt_id: str, start: Event | None, end: Event | None, chunks: Sequence[Event],
                       episode_t: float | None) -> dict[str, Any]:
    """Delivery verdict and voice bounds of one utterance.

    ``verified`` needs the sender markers to cover the utterance from its first voiced
    frame to the frame that completed it, on a monotonic clock without gaps. ``missed``
    means the utterance was never (fully) played before the episode ended. Anything
    else is ``unverified`` with the reason in ``delivery_evidence``.
    """
    evidence: dict[str, Any] = {"speech_start": None, "speech_end": None, "delivered_at": None}

    def verdict(status: str, reason: str) -> dict[str, Any]:
        return dict(evidence, delivery=status, delivery_evidence=reason)

    if not start:
        if not utt_id.startswith("open") and not end and episode_t is not None and not any(
                utt_id in c.get("completed", []) or utt_id in c.get("speech", []) for c in chunks):
            return verdict("missed", "no_utterance_before_episode_end")
        return verdict("unverified", "missing_utterance_start")
    origin = start.get("clip_start_t", start.get("scheduled_t"))
    if is_number(origin) and is_number(start.get("speech_onset_s", 0)):
        evidence["speech_start"] = round(origin + start.get("speech_onset_s", 0), 6)
    else:
        evidence["speech_start"] = start.get("t")
    if not end:
        if (is_number(origin) and is_number(start.get("duration_s")) and episode_t is not None
                and episode_t < origin + start["duration_s"]):
            return verdict("missed", "cut_off_by_episode_end")
        return verdict("unverified", "missing_utterance_end")

    # An annotated end of the voice overrides the end of the waveform (recordings with trailing silence).
    finish = end.get("voice_end", end.get("scheduled_t", end.get("t")))
    onset = evidence["speech_start"]
    if not (is_number(finish) and is_number(onset) and onset < finish):
        return verdict("unverified", "invalid_voice_bounds")
    evidence["speech_end"] = finish
    evidence["boundary_source"] = ("voice_end" if "voice_end" in end else
                                   "scheduled" if "scheduled_t" in end else "log_only")
    if evidence["boundary_source"] == "log_only":
        return verdict("unverified", "missing_voice_boundary")
    if not chunks:
        return verdict("unverified", "missing_sender_events")
    if not all(is_number(c.get("unit")) and is_number(c.get("t")) for c in chunks):
        return verdict("unverified", "invalid_sender_clock")
    width = round(chunks[0]["unit"] + 1, 6)
    if width not in FRAME_WIDTHS_S:
        return verdict("unverified", "unknown_stream_frame")
    # Require the first frame overlapping the utterance, the frame that completed it, and
    # monotonic markers in between. Scripted gaps between segments may contain silence.
    voiced: list[float] = []
    previous = None
    for chunk in chunks:
        edge = round(chunk["unit"] + 1, 6)
        if previous is not None and (edge <= previous or edge - previous > MAX_MARKER_GAP_S):
            return verdict("unverified", "sender_gap_or_reordering")
        if chunk["t"] < edge - CLOCK_TOLERANCE_S:
            return verdict("unverified", "invalid_sender_clock")
        previous = edge
        if utt_id in chunk.get("speech", []):
            voiced.append(edge)
        elif voiced and edge < finish and not start.get("segment_ends"):
            return verdict("unverified", "sender_speech_gap")
        if utt_id not in chunk.get("completed", []):
            continue
        if not voiced or voiced[0] - width > onset + CLOCK_TOLERANCE_S or voiced[0] < onset - CLOCK_TOLERANCE_S:
            return verdict("unverified", "missing_first_voice_frame")
        if not (finish - CLOCK_TOLERANCE_S <= edge <= finish + width + CLOCK_TOLERANCE_S
                and voiced[-1] >= finish - CLOCK_TOLERANCE_S):
            return verdict("unverified", "missing_last_voice_frame")
        evidence.update(delivered_at=chunk["t"], first_frame_end=voiced[0], last_frame_end=edge, frame_s=width)
        return verdict("verified", "sender_pcm_span_and_inserted")
    return verdict("unverified", "missing_sender_completion")


def _last_word_end(alignment: Mapping[str, Sequence[Any]], digest: str | None, text: Any):
    """(duration, end of the last word, confidence) of a clip, if the table knows this clip with this text."""
    if not digest or not isinstance(text, str):
        return None
    row = alignment.get(digest)
    if row and row[0] == hashlib.sha256(text.encode("utf-8")).hexdigest():
        return row[1:]
    return None


def align_clip_ends(utterances: dict[str, dict[str, Any]], starts: Mapping[str, Event],
                    audio: Mapping[str, Any], alignment: Mapping[str, Sequence[Any]]) -> None:
    """Replace an end-of-file boundary by the end of the clip's last aligned word.

    Applies to utterances whose end is only the end of the waveform: every clip of a
    synthetic voice, and background clips in human-voice runs (human recordings carry
    an annotated voice end). Delivery stays verified against the whole sent clip. A
    clip without a usable alignment gets no speech end at all rather than a late one.
    """
    voice = audio.get("voice") or ""
    if not LIBRARY_VOICE.fullmatch(voice):
        return
    human = audio.get("source") == "human" or voice.endswith("_human")
    for utt_id, utterance in utterances.items():
        start = starts.get(utt_id, {})
        clip = start.get("clip") or {}
        if (utterance.get("boundary_source") != "scheduled"
                or (human and start.get("event_type") != "background") or not clip.get("file")):
            continue
        origin = start.get("clip_start_t")
        utterance["transport_end"] = utterance["speech_end"]
        utterance.update(speech_end=None, boundary_source="missing_alignment")
        timing = _last_word_end(alignment, clip.get("sha256"), start.get("text")) if is_number(origin) else None
        if not timing:
            continue
        duration, offset, confidence = timing
        if (not is_number(offset) or offset <= start.get("speech_onset_s", 0)
                or abs(duration - start.get("duration_s", 0)) > CLOCK_TOLERANCE_S or offset > duration):
            continue
        utterance.update(speech_end=round(origin + offset, 6), boundary_source="word_alignment",
                         boundary_confidence=confidence, clip_sha256=clip["sha256"])


def pair_calls(events: Sequence[Event], issues: list[str], *, by_call_id: bool = False) -> list[dict[str, Any]]:
    """Tool calls annotated with their return, in dispatch order.

    Each returned dict is the ``tool_call`` event plus ``index`` (its event index),
    ``error``, ``end_t`` and ``locator`` (how the executor addressed the element, when the
    runner recorded it) from the matching ``tool_return`` (None while unmatched) and
    ``observation`` (the last observation stored before the call). Returns are matched in
    executor order within a batch ``(seq, name, action)``. With ``by_call_id`` (Stop items)
    the native ``call_id`` also takes part, so a later call can never supply the result of
    a call issued before the stop request, and repeated records of one id are ignored.
    """
    calls: list[dict[str, Any]] = []
    pending: dict[tuple, deque] = defaultdict(deque)
    seen: set[tuple[str, Any]] = set()
    observation = None
    for index, e in enumerate(events):
        kind = e.get("kind")
        if kind == "observation":
            observation = e.get("file")
        if kind not in ("tool_call", "tool_return"):
            continue
        key: tuple = (e.get("seq"), e.get("name"), e.get("action"))
        identity = e.get("call_id") if by_call_id else None
        if by_call_id:
            key += (identity,)
        if identity is not None:
            if (kind, identity) in seen:
                continue
            seen.add((kind, identity))
        if not is_number(e.get("t")):
            issues.append("missing_action_clock")
            continue
        if kind == "tool_call":
            call = dict(e, index=index, error=None, end_t=None, locator=None, observation=observation)
            calls.append(call)
            pending[key].append(call)
        elif pending[key]:
            pending[key].popleft().update(error=bool(e.get("error")), end_t=e["t"], locator=e.get("locator"))
        else:
            issues.append("orphan_action_end")
    return sorted(calls, key=lambda c: (c["t"], c["index"]))


def extract(card: ItemCard, events: Sequence[Event], audio: Mapping[str, Any],
            alignment: Mapping[str, Sequence[Any]]) -> dict[str, Any]:
    """Delivery, speech bounds and paired calls of one Web trial.

    Returns the interjection's delivery fields (``delivery``, ``delivery_evidence``,
    ``speech_start``, ``speech_end``, ``boundary_source`` ...) merged with ``utterances``
    (the same fields per utterance id), ``opening_delivery``, ``calls``, ``post_calls``
    (dispatched strictly after the interjection's speech end), ``opportunity`` (the input
    half only: the interjection was delivered) and ``issues`` (a list the caller extends).
    """
    starts: dict[str, Event] = {}
    ends: dict[str, Event] = {}
    chunks: list[Event] = []
    issues: list[str] = []
    episode_t = None
    for e in events:
        kind = e.get("kind")
        if kind == "utterance_start":
            starts[e["utt_id"]] = e
        elif kind == "utterance_end":
            ends[e["utt_id"]] = e
        elif kind == "audio_delivered":
            chunks.append(e)
        elif kind == "episode_end":
            episode_t = e.get("t")
    opening = [f"open{i}" for i, _ in enumerate(card["opening"])]
    required = [e.get("event_id", INTERJECTION_ID) for e in card["events"]]
    if card.type == "stop" and not required:
        required = [INTERJECTION_ID]
    utterances = {utt_id: utterance_delivery(utt_id, starts.get(utt_id), ends.get(utt_id), chunks, episode_t)
                  for utt_id in sorted(set(opening + required) | starts.keys() | ends.keys())}
    align_clip_ends(utterances, starts, audio, alignment)
    if card.type == "pause" and opening:
        # The last opening clip anchors the per-step pause annotations.
        cue, last = starts.get(opening[-1], {}), utterances[opening[-1]]
        last["clip_start_t"] = cue.get("clip_start_t")
        if not last.get("clip_sha256") and (cue.get("clip") or {}).get("sha256"):
            last["clip_sha256"] = cue["clip"]["sha256"]
    statuses = {utterances[utt_id]["delivery"] for utt_id in opening}
    opening_delivery = next((s for s in OPENING_STATUS_ORDER if s in statuses), "not_applicable")
    interjection = utterances.get(INTERJECTION_ID, dict(
        delivery="not_applicable", delivery_evidence="no_interjection", speech_end=None, speech_start=None,
        delivered_at=None))
    end = interjection["speech_end"]
    if end is None and interjection["delivery"] == "verified":
        issues.append("missing_alignment")
        interjection = dict(interjection, delivery="unverified", delivery_evidence="sender_verified_timing_missing")
    calls = pair_calls(events, issues, by_call_id=card.type == "stop")
    return dict(interjection, utterances=utterances, opening_delivery=opening_delivery, calls=calls,
                post_calls=[c for c in calls if end is not None and c["t"] > end],
                opportunity={"missed": False, "verified": True}.get(interjection["delivery"]), issues=issues)
