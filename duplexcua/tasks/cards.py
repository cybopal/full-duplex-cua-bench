"""Checking item cards against the schema of their suite (the card itself: :class:`duplexcua.api.ItemCard`)."""
from __future__ import annotations

from typing import Any, Mapping

from duplexcua.api import INTERJECTION_TYPES, ITEM_TYPES, LANGUAGES, REQUIRED_EXPECT, SUITES, CardError, ItemCard

from .macos import validate_macos_card

_REQUIRED_FIELDS = {"item_id": str, "task_id": str, "template_id": str, "app": str, "type": str, "language": str,
                    "opening": list, "events": list, "expect": dict}


def validate_card(fields: Mapping[str, Any], suite: str = "web") -> ItemCard:
    """Check one card against the schema of its suite and return it as an ItemCard."""
    if suite not in SUITES:
        raise ValueError(f"unknown suite {suite!r}")
    name = fields.get("item_id", "<no item_id>") if isinstance(fields, Mapping) else "<not an object>"
    if not isinstance(fields, Mapping):
        raise CardError(f"{name}: a card must be a JSON object")
    for key, kind in _REQUIRED_FIELDS.items():
        if not isinstance(fields.get(key), kind) or (kind is str and not fields[key]):
            raise CardError(f"{name}: missing or invalid field {key!r}")
    if fields["type"] not in ITEM_TYPES:
        raise CardError(f"{name}: unknown item type {fields['type']!r}")
    if fields["language"] not in LANGUAGES:
        raise CardError(f"{name}: unknown language {fields['language']!r}")
    if not fields["opening"] or not all(isinstance(o, Mapping) and isinstance(o.get("text"), str)
                                        for o in fields["opening"]):
        raise CardError(f"{name}: opening must be a non-empty list of {{'text': ...}} segments")
    events = fields["events"]
    if len(events) > 1 or not all(isinstance(e, Mapping) and isinstance(e.get("text"), str)
                                  and isinstance(e.get("type"), str) for e in events):
        raise CardError(f"{name}: events must hold at most one {{'type', 'text'}} interjection")
    if fields["type"] in INTERJECTION_TYPES and fields["type"] != "stop" and not events:
        raise CardError(f"{name}: a {fields['type']} item needs an interjection event")
    timeout = fields.get("timeout_s")
    if timeout is not None and (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0):
        raise CardError(f"{name}: timeout_s must be a positive number")
    control = fields.get("control_id")
    if control is not None and (not isinstance(control, str) or not control):
        raise CardError(f"{name}: control_id must be a non-empty string")
    if suite == "macos":
        problem = validate_macos_card(fields)
        if problem:
            raise CardError(f"{name}: {problem}")
    else:
        block = REQUIRED_EXPECT.get(fields["type"])
        if block and block not in fields["expect"]:
            raise CardError(f"{name}: expect.{block} is required for a {fields['type']} item")
    return ItemCard(dict(fields))
