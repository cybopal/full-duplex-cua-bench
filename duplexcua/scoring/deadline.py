"""Deadline gate: when the episode ran past its time limit, was the checked state reached in time?

A positive result only clears the gate. Delivery, the final-state check, required
order and spoken answers still apply.
"""
from __future__ import annotations

from math import isfinite
from typing import Any, Mapping, Sequence

from ..api import Event, ItemCard

# Checks whose state legitimately keeps moving after completion (a video keeps playing).
PLAYBACK_CHECKS = {("peertube", "check_play_version")}


def is_timestamp(value: Any) -> bool:
    return type(value) in (int, float) and isfinite(value) and value >= 0


def _proof(limit: Any, elapsed: Any, basis: str, observed: Any = None) -> dict[str, Any]:
    if not is_timestamp(limit) or not limit > 0 or not is_timestamp(elapsed):
        raise ValueError("invalid deadline clock")
    return {"limit_s": limit, "end_s": elapsed, "basis": basis, "observed_s": observed,
            "met": is_timestamp(observed) and observed <= min(limit, elapsed)}


def state_reached_in_time(card: ItemCard, events: Sequence[Event], *, limit: float, end_t: float,
                          collected_t: Any = None, has_collected_t: bool = False,
                          answer_segments: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Compare the last state seen before the cutoff with the state the final check judged.

    The gate is met (``met``) only with a timestamp of the checked state no later than
    ``min(limit, end_t)``: the collection time of the final state when the runner recorded
    one, else the last state sample before the cutoff, provided the sampled state did not
    change from then to the end. ``basis`` names the evidence or the reason it is missing.
    """
    def verdict(basis: str, when: Any = None) -> dict[str, Any]:
        return _proof(limit, end_t, basis, when)

    def changes_state(e: Event) -> bool:
        return e["kind"] == "state_change" or (e["kind"] == "tool_call" and bool(e.get("state_changing")))

    if card.type == "ask":
        spoken = answer_segments or []
        if not spoken or any(not is_timestamp(s.get("t")) or s["t"] > limit for s in spoken):
            return verdict("answer_not_observed_in_time")
    for e in events:
        if changes_state(e) and (not is_timestamp(e.get("t")) or e["t"] > limit):
            return verdict("change_outside_window")
    if has_collected_t:
        if is_timestamp(collected_t) and any(e["t"] > collected_t for e in events if changes_state(e)):
            return verdict("stale_snapshot")
        return verdict("timed_checker_state", collected_t)
    samples = [e for e in events if e["kind"] == "state_sample"]
    if not samples or any(not is_timestamp(e.get("t")) for e in samples):
        return verdict("missing_state_samples")
    samples.sort(key=lambda e: e["t"])
    # A failed read is ignored only if later sampling recovers; never on the final read.
    if samples[-1].get("error"):
        return verdict("missing_final_sample")
    samples = [e for e in samples if not e.get("error")]
    cutoff = min(limit, end_t)
    before = [e for e in samples if e["t"] <= cutoff]
    if not before or samples[-1]["t"] < cutoff:
        return verdict("missing_boundary_sample")
    anchor = before[-1]
    suffix = [e for e in samples if e["t"] >= anchor["t"]]
    basis = "matching_state_digests"
    if not anchor.get("hash") or any(e.get("hash") != anchor["hash"] for e in suffix):
        if not _only_playback_advanced(card, suffix):
            return verdict("state_changed_or_missing")
        basis = "same_playing_version"
    if any(e["kind"] == "state_change" and e["t"] > anchor["t"] for e in events):
        return verdict("commit_after_sample")
    return verdict(basis, anchor["t"])


def operations_finished_in_time(*, limit: float, end_t: float, writes: Sequence[Mapping[str, Any]],
                                goal_checked: bool, state_collected: bool, collected_t: Any = None,
                                has_collected_t: bool = False,
                                answer_end_times: Sequence[Any] | None = None) -> dict[str, Any]:
    """The gate for an environment without state samples: was all work finished before the cutoff?

    ``writes`` are the state-changing operations (``t``, ``end_t``, ``name``, ``error``). With
    a dated final state the gate is met when no write returned after it. Otherwise completion
    is inferred, never dated (``observed_s`` stays None, ``inferred`` is set): every write
    returned by ``min(limit, end_t)``, at least one succeeded, the final check passed
    (``goal_checked``) on a cleanly collected state (``state_collected``). For an item with a
    spoken answer, ``answer_end_times`` (the ends of the agent's audio) must all lie within
    the limit.
    """
    def verdict(basis: str, when: Any = None) -> dict[str, Any]:
        return _proof(limit, end_t, basis, when)

    if answer_end_times is not None:
        if not answer_end_times or any(not is_timestamp(t) or t > limit for t in answer_end_times):
            return verdict("answer_not_observed_in_time")
    if any(not is_timestamp(o["t"]) or not is_timestamp(o["end_t"])
           or not o["t"] <= o["end_t"] <= min(limit, end_t) for o in writes):
        return verdict("late_or_unfinished_operation")
    if has_collected_t:
        if is_timestamp(collected_t) and any(o["end_t"] > collected_t for o in writes):
            return verdict("stale_snapshot")
        return verdict("timed_checker_state", collected_t)
    if not writes or not any(o["name"] and o["error"] is False for o in writes):
        return verdict("missing_write_evidence")
    if not goal_checked:
        return verdict("missing_checked_goal")
    if not state_collected:
        return verdict("missing_final_collection")
    last = max(o["end_t"] for o in writes)
    return dict(verdict("bounded_local_operations", last), observed_s=None, last_write_return_s=last, inferred=True)


def _only_playback_advanced(card: ItemCard, samples: Sequence[Event]) -> bool:
    """True when the samples differ only by the playback position of the requested video advancing."""
    target = card.expect.get("pre") or {}
    if (card.app, target.get("fn")) not in PLAYBACK_CHECKS:
        return False
    reference, position = None, 0
    for sample in samples:
        state = dict(sample.get("digest") or {})
        history = state.pop("history", None)
        if not history or len(history[0]) != 2:
            return False
        current, value = history[0]
        if current != target["params"]["video_id"] or not is_timestamp(value) or value <= 0 or value < position:
            return False
        position = value
        other = (state, history[1:])
        if reference is not None and reference != other:
            return False
        reference = other
    return reference is not None
