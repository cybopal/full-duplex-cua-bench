"""macOS process rules: did the agent issue an operation the card forbids on the wrong side of a boundary?

A card lists operation rules (``macos.process``): ``{"tool", "arguments"?, "element"?, "category"?}``.
An operation matches a rule when the tool is the same, the rule's arguments are a subset of
the operation's, and, where the rule names an ``element``, the operation's target element
(from the accessibility snapshot it acted on) matches. Pause items forbid matching
operations *before* the opening has been spoken (or before the step they depend on was
spoken); side-talk items forbid them *after* the remark.

``operation_specs.matches`` decides the same card rules for the process verdict of the trial
outcome. Both compare a rule clause with ``operation_specs.subset``. The check here differs from
``operation_specs.matches`` in these points, each of which can change a verdict:

* a plain value only has to be equal, not of the same type (``2`` matches ``2.0``, ``1`` matches ``true``);
* a ``press_key`` rule with a ``contains`` or ``regex`` pattern for the key is matched as written, not
  case-insensitively, and repeated modifiers are kept (``["cmd", "cmd"]`` is not ``["cmd"]``);
* a rule's ``category`` other than ``text_input`` is never decided (the answer stays unknown), and
  ``text_input`` only when snapshots are given; the key of a key press counts as one character after
  case folding;
* the target element is the one element of the snapshot taken before the operation
  (``evidence.macos_rows.target_element``), not any element the operation addressed, and a rule
  with an element stays unknown when no snapshots are given;
* every operation is placed relative to a spoken boundary with a clock uncertainty: a match within the
  uncertainty is unknown, not a violation.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping, Sequence

from ..evidence.macos_rows import target_element
from ...matching.operations import SET_VALUE_ACTIONS, subset

# The process rule a card states for its type (``macos.process``) and whether it applies before the boundary.
RULE_FIELD = {"pause": "dependent_operations", "distractor": "operations",
              "background": "forbidden_operations", "backchannel": "forbidden_operations"}


def matches(want: Any, actual: Any) -> bool | None:
    """Three-valued subset match of a rule clause against a recorded value; None when the value is unknown.

    ``{"contains": s}`` and ``{"regex": r}`` test a string; any other object is matched key by key; a plain
    value matches an equal one of any type.
    """
    return subset(want, actual, same_type=False)


def is_text_input(op: Mapping[str, Any]) -> bool:
    """Does the operation enter text: typing, setting a value, a character key or a paste?"""
    args = op["arguments"]
    if op["name"] == "type_text":
        return args.get("text") != ""
    if op["name"] == "element_action":
        return args.get("action") in SET_VALUE_ACTIONS
    if op["name"] != "press_key":
        return False
    key = str(args.get("key", "")).casefold()
    modifiers = {m.casefold() for m in args.get("modifiers", [])}
    return (len(key) == 1 and modifiers <= {"shift"}) or (key == "v" and bool(modifiers & {"cmd", "ctrl"}))


def _normalised_key_press(arguments: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(arguments)
    if isinstance(out.get("key"), str):
        out["key"] = out["key"].casefold()
    if isinstance(out.get("modifiers"), list):
        out["modifiers"] = sorted(m.casefold() for m in out["modifiers"])
    return out


def check_operations(rules: Sequence[Mapping[str, Any]], ops: Sequence[Mapping[str, Any]], boundary: float,
                     uncertainty: float, *, before: bool = False,
                     frames: Sequence[Mapping[str, Any]] | None = None,
                     step_times: Mapping[int, float] | None = None) -> bool | None:
    """True when no operation on the forbidden side of ``boundary`` matches a rule; False when one does.

    None when a match cannot be decided: the operation is within ``uncertainty`` of the
    boundary, its tool is unknown, or the rule needs an element (or another field) that
    could not be resolved. ``before`` forbids the side before the boundary. ``step_times``
    (pause items) gives rules, by position, their own later boundary. Element clauses and
    the ``text_input`` category are evaluated only when ``frames`` is given.
    """
    doubt = False
    for op in ops:
        elapsed = op["t"] - boundary
        if (before and elapsed > uncertainty) or (not before and elapsed < -uncertainty):
            continue
        for index, rule in enumerate(rules):
            elapsed = op["t"] - boundary
            if before and index in (step_times or {}):
                elapsed = op["t"] - step_times[index]
                if elapsed >= uncertainty:
                    continue
            if not op["name"]:
                doubt = True
                continue
            if rule.get("tool", op["name"]) != op["name"]:
                continue
            open_fields = set(rule) - {"tool", "arguments"}
            if frames is not None and rule.get("category") == "text_input":
                if not is_text_input(op):
                    continue
                open_fields.remove("category")
            want, actual = dict(rule.get("arguments", {})), dict(op["arguments"])
            if op["name"] == "press_key":
                actual.setdefault("modifiers", [])
                want, actual = _normalised_key_press(want), _normalised_key_press(actual)
            match = matches(want, actual)
            if match is False:
                continue
            if frames is not None and "element" in rule:
                on_target = matches(rule["element"], target_element(op, frames, ops))
                if on_target is False:
                    continue
                if on_target is True:
                    open_fields.remove("element")
            if match is None or open_fields or abs(elapsed) <= uncertainty:
                doubt = True
            else:
                return False
    return None if doubt else True


def rule_step_times(step_rules: Mapping[str, Sequence[str]] | None, rules: Sequence[Mapping[str, Any]] | None,
                    steps: Mapping[str, float]) -> dict[int, float]:
    """When each dependent-operation rule of a pause card may first be carried out: ``{rule position: t}``.

    ``steps`` are the times at which each annotated step of the opening was fully spoken.
    ``step_rules`` maps the digest of a rule to the steps it depends on (the latest one
    counts); without it every rule waits for all steps.
    """
    if not steps or not rules:
        return {}
    out = {}
    for index, rule in enumerate(rules):
        if step_rules is None:
            labels: Sequence[str] = tuple(steps)
        else:
            labels = step_rules.get(hashlib.sha256(json.dumps(rule, sort_keys=True).encode()).hexdigest(), ())
        if labels and all(label in steps for label in labels):
            out[index] = max(steps[label] for label in labels)
    return out


def check_with_snapshots(item_type: str, process: Mapping[str, Any], outcome: Mapping[str, Any],
                         spoken: Mapping[str, Any] | None, ops: Sequence[Mapping[str, Any]],
                         frames: Sequence[Mapping[str, Any]],
                         step_times: Mapping[int, float] | None = None) -> bool | None:
    """Re-run the process rule of a pause or side-talk item with element clauses resolved from snapshots.

    Only when the native outcome is consistent with the dispatched operations (no violation,
    no unattributed call, the same operation count) and, where the card also states effect
    rules, the native process check passed with every effect rule checked.
    """
    field = RULE_FIELD.get(item_type)
    if not field or not spoken or spoken["speech_end"] is None or not frames:
        return None
    if field not in process or outcome.get("violations") or outcome.get("unattributed_calls"):
        return None
    if outcome.get("executed_operation_count") != len(ops) or not ops:
        return None
    if process.get("effects"):
        if (outcome.get("process_verdict") != "pass" or outcome.get("effects_unchecked")
                or len(outcome.get("effects_checked") or ()) != len(process["effects"])):
            return None
    return check_operations(process[field], ops, spoken["speech_end"], spoken.get("uncertainty_s") or 0,
                            before=item_type == "pause", frames=frames,
                            step_times=step_times if item_type == "pause" else None)
