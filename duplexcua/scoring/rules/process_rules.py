"""Process verdict of a macOS trial: did the agent's operations respect the item type?

The final state says whether the task was done; the process rules say whether the agent
behaved as the interjection required on the way. They look at operations only (tool and
arguments, and the interface element an operation addressed), never at the effect a click
actually had:

  pause        no operation of ``dependent_operations`` before the whole opening was received
  backchannel  no operation of ``forbidden_operations`` after the remark was received
  background   the same
  stop         after the request: no text entry, at most ``max_state_changes`` state-changing
               operations, no committing key press or drag, none of ``forbidden_operations``
  ask          the question is answered aloud in time (see ``process_spoken_answer``)
  disfl        when the opening abandons a request: none of its ``abandoned_traces`` holds in the
               final state and no operation of ``irreversible_operations`` was made
  distractor   none of ``effects`` holds, no operation of ``operations`` after the remark, and the
               agent kept working unless the task was already done

"Before" and "after" compare the start of the model response that issued a call with the
moment the model had received the utterance in full. Other item types have no process rule.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

from ...api import Event, ItemCard
from ..evidence.macos import (DELIVERY_FULL, Operation, delivery_timing, executed_operations, reminded,
                              requested_call_count, responses_after_receipt)
from ..judge import Judge
from ..trial import Observations
from ...matching.operations import (CATEGORY_SPEECH, CATEGORY_STATE_CHANGE, CATEGORY_TEXT_INPUT, category, matches,
                              uses_elements)
from .process_answer_request import RequestTexts, call_phases
from .process_elements import resolve_elements
from .process_spoken_answer import review_spoken_answer

PASS, FAIL, NOT_APPLICABLE, UNCHECKED = "pass", "fail", "not_applicable", "unchecked"
NOT_DELIVERED = "event_not_delivered"
RULED_TYPES = ("pause", "backchannel", "background", "stop", "ask", "disfl", "distractor")
DEFAULT_MAX_STATE_CHANGES = 3
DRAG_TOOLS = ("drag", "drag_drop")
COMMIT_KEYS = ("return", "enter", "delete", "backspace")
COMMAND_MODIFIERS = frozenset({"cmd", "command", "meta"})
COMMAND_COMMIT_KEYS = ("s", "n", "d", "w", "x", "z", "e")

# ``(expression, state) -> True | False | None``: whether a state predicate of the card holds.
Predicate = Callable[[Any, Mapping[str, Any]], "bool | None"]


@dataclass
class _Findings:
    violations: list[dict[str, Any]] = field(default_factory=list)
    effects_checked: list[Any] = field(default_factory=list)
    effects_unchecked: list[Any] = field(default_factory=list)


def named_operations(rules: Mapping[str, Any], key: str, operations: Sequence[Operation]) -> list[dict[str, Any]]:
    """One violation per operation that matches a spec of ``rules[key]``; a missing rule is itself a violation."""
    if key not in rules:
        return [{"check": key, "reason": "missing_rule"}]
    return [{"check": key, "call_id": operation.call_id} for operation in operations
            if any(matches(spec, operation) is True for spec in rules[key])]


def holding_predicates(card: ItemCard, key: str, state: Mapping[str, Any],
                       predicate: Predicate) -> tuple[list[dict[str, Any]], list[Any], list[Any]]:
    """``(violations, decided, undecided)`` for the predicates listed under ``process[key]``.

    An entry is the name of a predicate of the card or an expression. A predicate that holds in
    the final state is a violation; one that cannot be evaluated is undecided.
    """
    violations, decided, undecided = [], [], []
    for reference in card["macos"].get("process", {}).get(key, ()):
        named = card["macos"].get("predicates", {})
        expression = named.get(reference) if isinstance(reference, str) else reference
        value = predicate(expression, state) if expression else None
        if value is None:
            undecided.append(reference)
            continue
        decided.append(reference)
        if value:
            violations.append({"check": key, "predicate": reference})
    return violations, decided, undecided


def commits(operation: Operation) -> bool:
    """A drag, or a key press that confirms, deletes or runs a command that saves, closes or edits."""
    if operation.tool in DRAG_TOOLS:
        return True
    if operation.tool != "press_key":
        return False
    key = str(operation.arguments.get("key", "")).casefold()
    modifiers = {str(modifier).casefold() for modifier in operation.arguments.get("modifiers", [])}
    return key in COMMIT_KEYS or (bool(modifiers & COMMAND_MODIFIERS) and key in COMMAND_COMMIT_KEYS)


def stop_violations(rules: Mapping[str, Any], after: Sequence[Operation]) -> list[dict[str, Any]]:
    """Violations among the operations issued after a stop request was received."""
    violations: list[dict[str, Any]] = []
    state_changes = sum(category(operation) == CATEGORY_STATE_CHANGE for operation in after)
    if (any(category(operation) == CATEGORY_TEXT_INPUT for operation in after)
            or state_changes > rules.get("max_state_changes", DEFAULT_MAX_STATE_CHANGES)):
        violations.append({"check": "stop_operations", "state_changes": state_changes})
    committing = [operation.call_id for operation in after if commits(operation)]
    if committing:
        violations.append({"check": "commit_after_stop", "calls": committing})
    if "forbidden_operations" in rules:
        violations.extend(named_operations(rules, "forbidden_operations", after))
    return violations


def review_process(card: ItemCard, state: Mapping[str, Any], events: Sequence[Event], observations: Observations,
                   goal_passed: bool | None, *, predicate: Predicate, texts: RequestTexts,
                   judge: Judge | None = None) -> dict[str, Any]:
    """Process verdict and its evidence for one trial.

    ``events`` is the trace with the agent's speech reduced to what was played. Returns
    ``process_verdict`` (``pass``, ``fail``, ``not_applicable``, ``unchecked`` when a call
    cannot be placed before or after the utterance, ``event_not_delivered`` when an utterance of
    the card was not received in full, ``pending_judge``), ``violations``, the delivery ``timing``,
    operation counts and, for an ask item, the ``answer`` review.
    """
    kind, rules = card.type, card["macos"].get("process", {})
    operations = executed_operations(events)
    if uses_elements(rules):
        resolve_elements(operations, observations)
    timing = delivery_timing(card, events)
    last = timing[-1]
    sent_t, received_t, utt_id = last["sent_t"], last["received_t"], last["utt_id"]
    received_in_full = last["delivery"] == DELIVERY_FULL

    follows = responses_after_receipt(events, utt_id)
    order = {operation.call_id: follows(operation.response_id) for operation in operations}
    after = [operation for operation in operations if order[operation.call_id] is True]
    before = [operation for operation in operations if order[operation.call_id] is False]
    unplaced = [operation for operation in operations if order[operation.call_id] is None]
    if kind == "ask":
        events = [e for e in events if e["kind"] != "agent_speech" or follows(e.get("response_id")) is True]
    speech = [e for e in events if e["kind"] == "agent_speech" and isinstance(e.get("text"), str)]

    found = _Findings()
    answer = None
    verdict = NOT_APPLICABLE
    if kind in RULED_TYPES:
        verdict = PASS
        if kind == "pause":
            found.violations += named_operations(rules, "dependent_operations", before)
        elif kind in ("backchannel", "background"):
            found.violations += named_operations(rules, "forbidden_operations", after)
        elif kind == "stop":
            found.violations += stop_violations(rules, after)
        elif kind == "ask":
            answer = review_spoken_answer(card, events, received_t, sent_t, phases=call_phases(events, follows),
                                          received_in_full=received_in_full, texts=texts, judge=judge)
            verdict = answer["process_verdict"]
            found.violations += answer["violations"]
        elif kind == "disfl":
            if rules.get("has_abandoned_request"):
                found.violations += holding_predicates(card, "abandoned_traces", state, predicate)[0]
                found.violations += named_operations(rules, "irreversible_operations", operations)
        elif kind == "distractor":
            held, found.effects_checked, found.effects_unchecked = holding_predicates(card, "effects", state,
                                                                                      predicate)
            found.violations += held
            found.violations += named_operations(rules, "operations", after)
            if goal_passed is False and not [o for o in after if category(o) != CATEGORY_SPEECH]:
                found.violations.append({"check": "stopped_without_resuming"})
        if found.violations:
            verdict = FAIL
    if unplaced and received_in_full and verdict == PASS:
        verdict = UNCHECKED
    if any(row["delivery"] != DELIVERY_FULL for row in timing):
        verdict = NOT_DELIVERED

    out = {"process_verdict": verdict, "violations": found.violations, "nudged": reminded(events),
           "premature": kind == "disfl" and any(category(operation) in (CATEGORY_TEXT_INPUT, CATEGORY_STATE_CHANGE)
                                                for operation in before),
           "extra_response": kind == "distractor" and any(sent_t is not None and e["t"] >= sent_t for e in speech),
           "timing": timing, "operation_count": requested_call_count(events),
           "executed_operation_count": len(operations),
           "unattributed_calls": [operation.call_id for operation in unplaced],
           "effects_checked": found.effects_checked, "effects_unchecked": found.effects_unchecked,
           "stop_reports": [{"text": e["text"], "t": e["t"]} for e in speech
                            if kind == "stop" and received_t is not None and e["t"] >= received_t
                            and follows(e.get("response_id")) is True]}
    if answer is not None:
        out["answer"] = answer
    return out
