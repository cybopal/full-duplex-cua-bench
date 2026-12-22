"""Operation specs: the patterns a card uses to name tool calls in its process rules.

A spec is ``{"tool"?, "category"?, "arguments"?, "element"?}``. ``arguments`` and ``element``
are compared as subsets: every listed field must be present and equal; a field given as
``{"contains": text}`` or ``{"regex": pattern}`` is matched against a string. Matching is
three-valued: True, False, or None when a listed field is not recorded and nothing else
rules the call out.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass
class Operation:
    """One tool call of the agent that reached the executor.

    ``t`` / ``end_t`` are the start and end of its execution on the trace clock, ``observation``
    the reference of the structured observation the executor stored for it. ``elements`` holds
    the interface elements the call addressed once they were resolved (``None`` for one that
    could not be).
    """

    tool: str | None
    arguments: Mapping[str, Any]
    call_id: Any
    response_id: Any
    t: float
    end_t: float | None
    observation: str | None = None
    error: Any = False
    elements: list[Mapping[str, Any] | None] = field(default_factory=lambda: [None])


SPEECH_TOOLS = ("say", "finish_task")
OBSERVATION_TOOLS = frozenset({"observe", "screenshot", "read_element_text", "read_selection"})
SET_VALUE_ACTIONS = ("set_value", "AXSetValue")
PASTE_MODIFIERS = frozenset({"cmd", "ctrl"})
CATEGORY_SPEECH, CATEGORY_OBSERVATION = "speech", "observation"
CATEGORY_TEXT_INPUT, CATEGORY_STATE_CHANGE = "text_input", "state_change"


def types_text(tool: str | None, arguments: Mapping[str, Any]) -> bool:
    """Whether a call enters text: typing, a printable key, or a paste."""
    if tool == "type_text":
        return arguments.get("text") != ""
    if tool != "press_key":
        return False
    key = arguments.get("key", "")
    modifiers = {modifier.lower() for modifier in arguments.get("modifiers", [])}
    return (len(key) == 1 and modifiers <= {"shift"}) or (key.lower() == "v" and bool(modifiers & PASTE_MODIFIERS))


def category(operation: Operation) -> str:
    """``speech``, ``observation``, ``text_input`` or ``state_change``.

    Anything that is not speech, reading or text entry counts as a state change, including
    pointer moves and focus changes: their effect cannot be told from the call.
    """
    tool, arguments = operation.tool, operation.arguments
    if tool in SPEECH_TOOLS:
        return CATEGORY_SPEECH
    if tool in OBSERVATION_TOOLS:
        return CATEGORY_OBSERVATION
    if types_text(tool, arguments) or (tool == "element_action" and arguments.get("action") in SET_VALUE_ACTIONS):
        return CATEGORY_TEXT_INPUT
    return CATEGORY_STATE_CHANGE


def subset(wanted: Any, actual: Any, *, same_type: bool = True) -> bool | None:
    """Whether ``actual`` contains ``wanted``; None when ``actual`` or a wanted field of it is not recorded.

    A plain value must be equal and, with ``same_type``, of the same type (``1`` is then neither ``True`` nor
    ``1.0``).
    """
    if actual is None:
        return None
    if isinstance(wanted, dict):
        if set(wanted) == {"contains"}:
            return isinstance(actual, str) and wanted["contains"] in actual
        if set(wanted) == {"regex"}:
            return isinstance(actual, str) and re.search(wanted["regex"], actual) is not None
        if not isinstance(actual, dict):
            return False
        values = [subset(value, actual[key], same_type=same_type) if key in actual else None
                  for key, value in wanted.items()]
        return False if False in values else None if None in values else True
    return (not same_type or type(wanted) is type(actual)) and wanted == actual


def _fold_key_press(arguments: dict[str, Any]) -> None:
    if isinstance(arguments.get("key"), str):
        arguments["key"] = arguments["key"].casefold()
    modifiers = arguments.get("modifiers")
    if isinstance(modifiers, (list, tuple)) and all(isinstance(modifier, str) for modifier in modifiers):
        arguments["modifiers"] = sorted({modifier.casefold() for modifier in modifiers})


def _arguments_match(spec: Mapping[str, Any], operation: Operation) -> bool | None:
    actual, wanted = dict(operation.arguments), dict(spec.get("arguments", {}))
    if operation.tool == "press_key":
        # Key names and modifiers are compared without regard to case or order.
        actual.setdefault("modifiers", [])
        _fold_key_press(wanted)
        _fold_key_press(actual)
        rule = wanted.get("key")
        if isinstance(rule, dict):
            if set(rule) == {"contains"} and isinstance(rule["contains"], str):
                wanted["key"] = {"contains": rule["contains"].casefold()}
            elif set(rule) == {"regex"} and isinstance(rule["regex"], str):
                wanted["key"] = {"regex": re.compile(rule["regex"], re.I)}
    return subset(wanted, actual)


def matches(spec: Mapping[str, Any], operation: Operation) -> bool | None:
    """Whether a call is one the spec names.

    With an ``element`` pattern the call matches when any element it addressed matches; an
    unresolved element leaves the answer unknown unless another one matches.
    """
    if "tool" in spec and spec["tool"] != operation.tool:
        return False
    if "category" in spec and spec["category"] != category(operation):
        return False
    arguments = _arguments_match(spec, operation)
    if "element" not in spec or arguments is False:
        return arguments
    values = [subset(spec["element"], element) if element is not None else None for element in operation.elements]
    element = True if True in values else None if None in values else False
    if element is False:
        return False
    return None if arguments is None or element is None else True


def uses_elements(rules: Mapping[str, Any]) -> bool:
    """Whether any spec list of a card's process rules names an interface element."""
    return any("element" in spec for value in rules.values() if isinstance(value, list)
               for spec in value if isinstance(spec, dict))
