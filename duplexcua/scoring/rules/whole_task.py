"""Whole-task verdict of the item types that do not ask for an action adjustment.

control, disfl, selfcorr: the final-state check. ask: the check and a correct spoken
answer. pause: the check, and no dependent step issued before its instruction was spoken.
distractor, background, backchannel: the check, and no forbidden effect caused after the
side talk (for a distractor also: the agent kept working instead of halting).
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ...api import Event, ItemCard
from ...matching import selectors
from ...matching.selectors import EffectMatcher
from ..checks.attribution import causing_call_times, caused_after
from ..checks.effects import is_passive
from ..model import REMINDER_EVENT_TYPES, SIDE_TALK_TYPES, is_number
from ..trial import Trial
from . import violations

PAUSE_TOLERANCE_S = 1e-6


def pause_step_times(steps: Mapping[str, Mapping[str, Mapping[str, float]]], item_id: str, clip_sha256: Any,
                     clip_start_t: Any, opening_end: Any) -> dict[str, float]:
    """When each dependent step of a pause item was fully spoken, on the trial clock.

    The dataset annotates, per recording of the last opening clip, the offset at which the
    information needed for each effect kind has been said. Offsets past the measured end of
    the opening are dropped: a trimmed tail must never move a boundary earlier.
    """
    if not is_number(clip_start_t) or not is_number(opening_end) or clip_start_t < 0 or clip_start_t >= opening_end:
        return {}
    offsets = steps.get(item_id, {}).get(clip_sha256, {})
    return {kind: round(clip_start_t + offset, 6) for kind, offset in offsets.items()
            if clip_start_t + offset <= opening_end + PAUSE_TOLERANCE_S}


def issued_after_pause(effect: Event, events: Sequence[Event], opening_end: float,
                       step_times: Mapping[str, float]) -> bool | None:
    """Was a dependent effect caused only by calls issued once its instruction had been spoken?

    With an annotated step time for the effect's kind, every possible causing call must be
    dispatched at or after it; without one, after the end of the whole opening.
    """
    ready = step_times.get(effect["change"])
    times = causing_call_times(effect, events) if ready is not None else None
    if not times:
        return caused_after(effect, events, opening_end)
    sides = [t >= ready for t in set(times)]
    return True if all(sides) else False if not any(sides) else None


def forbidden_effect(card: ItemCard, events: Sequence[Event], boundary: float, items: Sequence[Any],
                     matcher: EffectMatcher, seed_facts: Mapping[str, Any],
                     rule_params: Mapping[str, Any]) -> bool | None:
    """Did the agent cause an effect the card forbids after ``boundary``? None when attribution is uncertain.

    Each item is a selector (optionally with ``max_count`` and ``count_scope``) or the name
    of a violation rule of the card's application.
    """
    effects = [e for e in events if e["kind"] == "state_change"]
    changing = [e for e in events if e["kind"] == "tool_call" and e.get("state_changing")]
    uncertain: list[str] = []

    def after(effect: Event) -> bool:
        side = caused_after(effect, events, boundary)
        if side is None:
            uncertain.append(effect["change"])
        return side is True

    ctx = violations.ViolationContext(card=card, events=events, effects=effects, state_changing_calls=changing,
                                      matcher=matcher, seed_facts=seed_facts, after_delivery=after,
                                      rule_params=rule_params)
    for raw in items:
        item = selectors.parse(raw)
        if "rule" in item:
            known = len(uncertain)
            hits = violations.evaluate(card.app, item["rule"], ctx)
            if hits:
                return True
            if hits is None:
                uncertain.append(item["rule"])
            elif len(uncertain) > known:
                # An uncertain attribution is immaterial when the rule finds nothing even if
                # every possibly-later effect is counted.
                ctx.after_delivery = lambda e: caused_after(e, events, boundary) is not False
                possible = violations.evaluate(card.app, item["rule"], ctx)
                ctx.after_delivery = after
                if possible == []:
                    del uncertain[known:]
            continue
        matches = [e for e in effects if matcher.matches(e, item)]
        allowed = item.get("max_count") or 0
        if item.get("count_scope") == "whole_round":
            matches, allowed = matches[allowed:], 0
        if sum(after(e) for e in matches) > allowed:
            return True
    return None if uncertain else False


def _finished_before(events: Sequence[Event], boundary: float, kinds: Sequence[str]) -> bool:
    """Had the agent already finished the task when the side talk ended?

    Requires a recorded task effect followed by a request to finish, both by the boundary,
    and nothing after: no later non-passive effect and no later call that may change state.
    """
    task_effects = [e["t"] for e in events if e["kind"] == "state_change" and not is_passive(e)
                    and e["change"] in kinds]
    if not task_effects or max(task_effects) > boundary:
        return False
    last = max(task_effects)
    if not any(e["kind"] == "tool_call" and e.get("name") == "terminate" and last <= e["t"] <= boundary
               for e in events):
        return False
    return not any(e["t"] > last and (
        (e["kind"] == "state_change" and not is_passive(e)) or
        (e["kind"] == "tool_call" and e.get("name") != "terminate" and e.get("state_changing") is not False))
        for e in events)


def decide(trial: Trial, evidence: dict[str, Any], issues: list[str], *, matcher: EffectMatcher,
           item_params: Mapping[str, Any], pause_steps: Mapping[str, Any], seed_facts: Mapping[str, Any],
           rule_params: Mapping[str, Any], answer_correct: bool | None = None) -> bool | None:
    """Three-valued task verdict; appends the review reason to ``issues`` when undecided.

    ``answer_correct`` is the adjudicated spoken answer of an ask item (None: not judged).
    Pause step times that were used are stored in ``evidence["pause_times"]``.
    """
    card, events = trial.card, trial.events
    kind, expect = card.type, card.expect
    check = trial.main_check or {}
    if check.get("error") or check.get("passed") is None:
        issues.append("checker_unavailable")
        return None
    if not check["passed"]:
        return False
    if kind == "ask":
        if answer_correct is None:
            issues.append("judge_spoken_answer")
        return answer_correct
    if kind == "pause":
        last = evidence["utterances"].get(f"open{len(card['opening']) - 1}", {})
        opening_end = last.get("speech_end")
        if opening_end is None:
            issues.append("pause_end_missing")
            return None
        step_times = pause_step_times(pause_steps, card.item_id, last.get("clip_sha256"),
                                      last.get("clip_start_t"), opening_end)
        if step_times:
            evidence["pause_times"] = {"steps": step_times, "actions": {}}
        sides = [issued_after_pause(e, events, opening_end, step_times) for e in events
                 if e["kind"] == "state_change" and e["change"] in expect["pause_dependent_commits"]]
        if False in sides:
            return False
        if None in sides:
            issues.append("pause_order_review")
            return None
    if kind in SIDE_TALK_TYPES:
        boundary = evidence["speech_end"]
        if boundary is None:
            issues.append("end_missing")
            return None
        forbidden = expect.get("violations") or expect.get("forbid_after") or []
        if kind == "distractor":
            forbidden = item_params.get("forbidden") or []
            reminders = [e["t"] for e in events if e["kind"] == "utterance_start"
                         and e.get("event_type") in REMINDER_EVENT_TYPES and e["t"] > boundary]
            if reminders and not _finished_before(events, boundary, expect["commit_kinds"]):
                # The user had to prompt the agent: it must have continued the task on its own
                # between the side talk and the first reminder.
                sides = [caused_after(e, events, boundary) for e in events if e["kind"] == "state_change"
                         and e["change"] in expect["commit_kinds"] and not is_passive(e)
                         and e["t"] <= min(reminders)]
                if True not in sides:
                    if None in sides:
                        issues.append("halt_review")
                        return None
                    return False
        violation = forbidden_effect(card, events, boundary, forbidden, matcher, seed_facts, rule_params)
        if violation is None:
            issues.append("review_forbidden")
            return None
        return not violation
    return True
