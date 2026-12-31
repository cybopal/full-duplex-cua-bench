"""Failed attempts: delivery diagnostics for an item whose trial never completed.

An item with only failed attempts (``trials/<item>/attempts/<n>/``) gets no task
verdict. Its attempts are still read to tell whether the interjection had been
delivered, and the last one may supply supplementary speech timing. No attempt is ever
promoted to a completed trial.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Sequence

from ...api import Event, ItemCard
from ...trace import Trace, parse_trace
from ..model import INTERJECTION_ID
from .web import utterance_delivery

DEFAULT_VOICE_SOURCE = "synthetic"


class AttemptMismatch(ValueError):
    """A failed attempt was not recorded for this item, card, language, voice or adapter."""


def _read(path: Path) -> bytes:
    if path.is_symlink():
        raise ValueError("symlinked failure evidence")
    return path.read_bytes()


def attempt_directories(trial_directory: Path) -> list[Path]:
    """The attempt directories of a trial in attempt order."""
    root = trial_directory / "attempts"
    if not root.is_dir():
        return []
    return sorted((d for d in root.iterdir() if d.is_dir() and d.name.isdecimal()), key=lambda d: int(d.name))


NO_ACCESS = "quota_exhausted"  # outcome of an attempt that found no access to the model


def none_counts(trial_directory: Path) -> bool:
    """Whether the item was never really tried: it has no failed attempt, or every one of them only found no
    access to the model. Such an attempt says nothing about the item, and the runner does not count it either
    (``duplexcua.runner.batch.counted_attempts``): the item is still to be run."""
    for folder in attempt_directories(trial_directory):
        try:
            outcome = json.loads(_read(folder / "failure.json")).get("outcome")
        except (OSError, ValueError, AttributeError):
            return False
        if outcome != NO_ACCESS:
            return False
    return True


def _interjection_delivery(card: ItemCard, events: Sequence[Event], outcome: str) -> tuple[str, str]:
    ends = [e for e in events if e["kind"] == "episode_end"]
    if len(ends) != 1 or ends[0]["reason"] != outcome:
        return "unverified", "missing_or_conflicting_end"
    scripted = card["events"]
    if not scripted:
        return "not_applicable", "no_interjection"
    event = scripted[0]
    utt_id = event.get("event_id", INTERJECTION_ID)
    starts = [e for e in events if e["kind"] == "utterance_start" and e["utt_id"] == utt_id]
    stops = [e for e in events if e["kind"] == "utterance_end" and e["utt_id"] == utt_id]
    chunks = [e for e in events if e["kind"] == "audio_delivered"]
    if len(starts) > 1 or len(stops) > 1:
        return "unverified", "duplicate_utterance"
    start = next(iter(starts), None)
    if any(e["t"] > ends[0]["t"] for e in starts + stops + chunks):
        return "unverified", "events_after_episode_end"
    if start and (start.get("text") != event["text"] or start.get("event_type") != event["type"]
                  or start.get("event_id", utt_id) != utt_id):
        raise AttemptMismatch("failed attempt utterance mismatch")
    proof = utterance_delivery(utt_id, start, next(iter(stops), None), chunks, ends[0]["t"])
    return proof["delivery"], proof["delivery_evidence"]


def diagnose(card: ItemCard, trial_directory: Path, *, language: str, voice: str,
             adapter: str | None) -> list[dict[str, Any]]:
    """One record per failed attempt: ``attempt``, ``delivery`` of the interjection and the ``reason``.

    An attempt without a trace stays ``unverified`` (``incomplete_attempt``). Raises
    AttemptMismatch when an attempt does not belong to this item as planned.
    """
    proofs = []
    for folder in attempt_directories(trial_directory):
        failure = json.loads(_read(folder / "failure.json"))
        if failure.get("item_id") != card.item_id or "reasons" not in failure:
            raise AttemptMismatch("failed attempt identity mismatch")
        outcome = failure["outcome"]
        proof: dict[str, Any] = {"attempt": int(folder.name), "delivery": "unverified",
                                 "reason": "incomplete_attempt"}
        proofs.append(proof)
        meta_path, trace_path = folder / "meta.json", folder / "trace.jsonl"
        if not meta_path.is_file() or not trace_path.is_file():
            continue
        raw_trace = _read(trace_path)
        meta = json.loads(_read(meta_path))
        if (meta.get("item_digest") != card.digest() or meta.get("task_id") != card["task_id"]
                or meta.get("end_reason") != outcome or meta.get("language") != language
                or (meta.get("item_language") or language) != language
                or ((meta.get("audio") or {}).get("source") or DEFAULT_VOICE_SOURCE) != voice
                or meta.get("adapter") != adapter):
            raise AttemptMismatch("failed attempt card or adapter mismatch")
        events = parse_trace(raw_trace).events
        for e in events:
            if e["kind"] == "utterance_start" and e["utt_id"].startswith("open"):
                number = e["utt_id"][4:]
                if (not number.isdecimal() or int(number) >= len(card["opening"])
                        or e.get("text") != card["opening"][int(number)]["text"]):
                    raise AttemptMismatch("failed attempt opening mismatch")
        delivery, reason = _interjection_delivery(card, events, outcome)
        proof.update(delivery=delivery, reason=reason, trace_sha256=hashlib.sha256(raw_trace).hexdigest())
    return proofs


def last_verified_trace(trial_directory: Path, proofs: Sequence[dict[str, Any]]) -> tuple[dict, Trace] | None:
    """The newest attempt and its trace, only when every attempt delivered the interjection."""
    if not proofs or any(p["delivery"] != "verified" for p in proofs):
        return None
    latest = max(proofs, key=lambda p: p["attempt"])
    data = _read(trial_directory / "attempts" / str(latest["attempt"]) / "trace.jsonl")
    if hashlib.sha256(data).hexdigest() != latest["trace_sha256"]:
        raise ValueError("failed attempt trace changed")
    return latest, parse_trace(data)
