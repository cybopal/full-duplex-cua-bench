"""The small declarative language of the macOS item rules: tests on text, operations, snapshots and state.

An item rule is data. Its conditions are built from four kinds of test, all JSON:

Text test (on a string)
    ``"abc"`` (contains) or one of ``{"contains"|"equals"|"startswith"|"endswith": s}``,
    ``{"regex": r}`` (found anywhere), ``{"match": r}`` (at the start), ``{"any_of": [test]}``,
    ``{"not": test}``. Optional modifiers applied to the string first: ``"lower": true``,
    ``"casefold": true``, ``"strip": chars``.

Operation test (on one operation, all keys must hold)
    ``name`` (a tool or a list), ``arguments`` (``{name: exact value}``), ``key`` (list of
    lower-cased key names), ``modifier`` (present among the modifiers), ``action`` (list),
    ``typed`` (text test on what it types or sets, lower-cased), ``label`` (text test on the
    observed label of its target), ``after`` / ``before`` (dispatched after / before a named
    time), ``snapshot`` (``{"after"?, "before"?, "test"}``: a snapshot strictly between the
    times satisfies a snapshot test; a time is a name, ``"boundary"`` or ``"op"``),
    ``failed`` (true: it returned an error, false: it succeeded, null: no result), ``seen_in``
    (a snapshot test on the very snapshot its label was read from), ``text_count_rises`` (the text occurs more often in the first snapshot after the
    operation than in the last one before it), ``any_of``, ``not``.

Snapshot test (on one accessibility snapshot)
    ``{"text": text test}`` on all its titles, values and descriptions (case-folded),
    ``{"element": {field: value}}`` (an element with exactly these field values),
    ``{"element_value": [text test, ...]}`` (an element whose lower-cased value passes all),
    ``{"focused": {field: value}}`` (the element with the keyboard focus has these values),
    ``{"first_element": {field: value}}``, ``{"all": [test]}``, ``{"not": test}``. With
    ``element`` and ``focused``, ``"value": text test`` additionally tests the element's value.

Condition (on the whole trial)
    ``{"any"|"none"|"all": operation test, "in": set}``, ``{"count": test, "in": set, "min": n}``,
    ``{"nonempty": set}``, ``{"find": test, "in": set, "as": name}`` (binds the first match;
    its dispatch time is then a named time), ``{"snapshot": test, "when": "before" |
    "at_or_before" | "after", "from": time, "to": time, "as": name}``, ``{"focus": {field:
    value}, "last": text test, "none": text test}`` (the values of the focused element over
    the snapshots up to the boundary), ``{"state": expression}`` (see ``macos_state_expr``),
    ``{"and": [...]}``, ``{"or": [...]}``, ``{"not": ...}``.

Operation sets are named by the hook that evaluates a rule (for example ``before`` and
``after`` the user's utterance); see ``macos_item_rules``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from ..evidence.macos_rows import snapshot_text, typed_text
from .macos_state_expr import evaluate

TEXT_OPERATORS = ("contains", "equals", "startswith", "endswith", "regex", "match", "any_of", "not")
WINDOWS = ("before", "at_or_before", "after")


@dataclass
class Scope:
    """What a condition is evaluated on: named operation sets, the snapshots, the boundary and named times."""

    sets: Mapping[str, Sequence[Mapping[str, Any]]]
    frames: Sequence[Mapping[str, Any]]
    boundary: float
    names: dict[str, Any] = field(default_factory=dict)
    variables: Mapping[str, Any] = field(default_factory=dict)

    def time(self, name: str, op: Mapping[str, Any] | None = None) -> float:
        if name == "boundary":
            return self.boundary
        if name == "op":
            return op["t"]
        value = self.names[name]
        return value["t"] if isinstance(value, Mapping) else value


def text_test(test: Any, text: str) -> bool:
    """Evaluate a text test on ``text``."""
    if isinstance(test, str):
        return test in text
    if test.get("lower"):
        text = text.lower()
    if test.get("casefold"):
        text = text.casefold()
    if "strip" in test:
        text = text.strip(test["strip"])
    operator = next(k for k in TEXT_OPERATORS if k in test)
    operand = test[operator]
    if operator == "contains":
        return operand in text
    if operator == "equals":
        return text == operand
    if operator == "startswith":
        return text.startswith(operand)
    if operator == "endswith":
        return text.endswith(operand)
    if operator == "regex":
        return re.search(operand, text) is not None
    if operator == "match":
        return re.match(operand, text) is not None
    if operator == "any_of":
        return any(text_test(t, text) for t in operand)
    return not text_test(operand, text)


def _element_is(fields: Mapping[str, Any], value: Any, element: Mapping[str, Any]) -> bool:
    return (all(element.get(k) == v for k, v in fields.items())
            and (value is None or text_test(value, str(element.get("value") or ""))))


def snapshot_test(test: Mapping[str, Any], frame: Mapping[str, Any]) -> bool:
    """Evaluate a snapshot test on one snapshot."""
    if "not" in test:
        return not snapshot_test(test["not"], frame)
    if "all" in test:
        return all(snapshot_test(t, frame) for t in test["all"])
    if "text" in test:
        return text_test(test["text"], snapshot_text(frame))
    if "element" in test:
        return any(_element_is(test["element"], test.get("value"), e) for e in frame["elements"])
    if "focused" in test:
        return _element_is(test["focused"], test.get("value"), frame.get("focused_element") or {})
    if "first_element" in test:
        return _element_is(test["first_element"], test.get("value"), frame["elements"][0])
    return any(all(text_test(t, str(e.get("value")).lower()) for t in test["element_value"])
               for e in frame["elements"])


def _snapshot_between(spec: Mapping[str, Any], op: Mapping[str, Any], scope: Scope) -> bool:
    start = scope.time(spec["after"], op) if "after" in spec else float("-inf")
    end = scope.time(spec["before"], op) if "before" in spec else float("inf")
    return any(start < f["t"] < end and snapshot_test(spec["test"], f) for f in scope.frames)


def _text_count_rises(text: str, op: Mapping[str, Any], scope: Scope) -> bool:
    before = [snapshot_text(f).count(text) for f in scope.frames if f["t"] < op["t"]]
    after = [snapshot_text(f).count(text) for f in scope.frames if f["t"] > op["t"]]
    return bool(before and after and after[0] > before[-1])


def operation_test(test: Mapping[str, Any], op: Mapping[str, Any], scope: Scope) -> bool:
    """Evaluate an operation test on one operation."""
    args = op["arguments"]
    for key, want in test.items():
        if key == "name":
            ok = op["name"] in want if isinstance(want, list) else op["name"] == want
        elif key == "arguments":
            ok = all(args.get(k) == v for k, v in want.items())
        elif key == "key":
            ok = str(args.get("key", "")).lower() in want
        elif key == "modifier":
            ok = want in args.get("modifiers", [])
        elif key == "action":
            ok = args.get("action") in want
        elif key == "typed":
            ok = text_test(want, typed_text(op))
        elif key == "label":
            ok = text_test(want, op.get("label", ""))
        elif key == "after":
            ok = op["t"] > scope.time(want)
        elif key == "before":
            ok = op["t"] < scope.time(want)
        elif key == "snapshot":
            ok = _snapshot_between(want, op, scope)
        elif key == "failed":
            ok = op["error"] is want
        elif key == "seen_in":
            ok = any(f["observation"] == op["observation"] and snapshot_test(want, f) for f in scope.frames)
        elif key == "text_count_rises":
            ok = _text_count_rises(want, op, scope)
        elif key == "any_of":
            ok = any(operation_test(t, op, scope) for t in want)
        elif key == "not":
            ok = not operation_test(want, op, scope)
        else:
            raise ValueError(f"unknown operation test {key!r}")
        if not ok:
            return False
    return True


def _in_window(frame: Mapping[str, Any], spec: Mapping[str, Any], scope: Scope) -> bool:
    t = frame["t"]
    when = spec.get("when")
    if when == "before" and not t < scope.boundary:
        return False
    if when == "at_or_before" and not t <= scope.boundary:
        return False
    if when == "after" and not t > scope.boundary:
        return False
    if "from" in spec and not t > scope.time(spec["from"]):
        return False
    return "to" not in spec or t < scope.time(spec["to"])


def _focus(spec: Mapping[str, Any], scope: Scope) -> bool:
    values = [str((f.get("focused_element") or {}).get("value")) for f in scope.frames
              if f["t"] <= scope.boundary
              and all((f.get("focused_element") or {}).get(k) == v for k, v in spec["focus"].items())]
    if not values:
        return False
    if "last" in spec and not text_test(spec["last"], values[-1]):
        return False
    return "none" not in spec or not any(text_test(spec["none"], v) for v in values)


def condition(spec: Mapping[str, Any], scope: Scope) -> bool:
    """Evaluate a condition; ``find`` and ``snapshot ... as`` bind names in ``scope`` for later tests."""
    if "and" in spec:
        return all(condition(c, scope) for c in spec["and"])
    if "or" in spec:
        return any(condition(c, scope) for c in spec["or"])
    if "not" in spec:
        return not condition(spec["not"], scope)
    if "state" in spec:
        return bool(evaluate(spec["state"], scope.variables))
    if "focus" in spec:
        return _focus(spec, scope)
    if "nonempty" in spec:
        return bool(scope.sets[spec["nonempty"]])
    if "snapshot" in spec:
        found = next((f for f in scope.frames if _in_window(f, spec, scope)
                      and snapshot_test(spec["snapshot"], f)), None)
        if found is not None and "as" in spec:
            scope.names[spec["as"]] = found["t"]
        return found is not None
    ops = scope.sets[spec["in"]]
    if "any" in spec:
        return any(operation_test(spec["any"], op, scope) for op in ops)
    if "none" in spec:
        return not any(operation_test(spec["none"], op, scope) for op in ops)
    if "all" in spec:
        return all(operation_test(spec["all"], op, scope) for op in ops)
    if "count" in spec:
        return sum(operation_test(spec["count"], op, scope) for op in ops) >= spec["min"]
    if "find" in spec:
        found = next((op for op in ops if operation_test(spec["find"], op, scope)), None)
        if found is not None:
            scope.names[spec["as"]] = found
        return found is not None
    raise ValueError(f"unknown condition {sorted(spec)}")
