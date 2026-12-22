"""The macOS part of an item card: the ``macos`` block and the operation trigger of an event.

A macOS card builds on a base task (``task_id``; ``expect.to_task`` names the second task of a
switch or insert item). Its final state is checked by the base task's check under ``expect``
(``mode`` ``base`` runs every check of the task, ``checks`` a selection) and the named state
predicates of the ``macos`` block:

  predicates           ``{name: expression over the collected state}``
  predicate_contracts  ``{name: {"reversible", "restored_by"}}`` for undo items
  override             replacement parameters for the base task's check
  forbid               names of predicates that must not hold
  final_source         ``"expect"``: the fields above and ``expect`` are the final expectation;
                       ``"voice_final"``: ``voice_final`` replaces them
  voice_final          ``{expect, predicates, override, forbid}``, the expectation reviewed for spoken runs
  process              rules on the agent's operations for the item's type (see REQUIRED_PROCESS)
  extra_collect, music_names
                       per-item parameters of the final check and of the final state collection

The event of a macOS card carries ``trigger``: ``{"kind": "steps", "count"}``,
``{"kind": "elapsed", "seconds"}`` or ``{"kind": "after_operation", "operation", "delay_s"}``,
optionally with a ``fallback`` of kind ``steps`` or ``elapsed`` and ``require_prerequisite``.
"""
from __future__ import annotations

from typing import Any, Mapping

FINAL_SOURCES = ("expect", "voice_final")
EXPECT_MODES = ("base", "checks")
PAIR_TYPES = ("switch", "insert")
TRIGGER_KINDS = ("steps", "elapsed", "after_operation")
FALLBACK_KINDS = ("steps", "elapsed")
# The rule every card of a type must state in ``macos.process``.
REQUIRED_PROCESS = {"pause": "dependent_operations", "backchannel": "forbidden_operations",
                    "background": "forbidden_operations", "stop": "max_state_changes", "ask": "answers",
                    "disfl": "has_abandoned_request", "distractor": "operations"}


def _trigger_problem(trigger: Any) -> str | None:
    if not isinstance(trigger, Mapping) or trigger.get("kind") not in TRIGGER_KINDS:
        return f"an event needs a trigger of kind {', '.join(TRIGGER_KINDS)}"
    if trigger["kind"] == "after_operation" and not isinstance(trigger.get("operation"), Mapping):
        return "an after_operation trigger needs an operation"
    fallback = trigger.get("fallback")
    if fallback is not None and (not isinstance(fallback, Mapping) or fallback.get("kind") not in FALLBACK_KINDS):
        return f"a trigger fallback must be of kind {', '.join(FALLBACK_KINDS)}"
    return None


def validate_macos_card(fields: Mapping[str, Any]) -> str | None:
    """The first schema problem of a macOS card whose shared fields are valid, or None."""
    item_type, expect, block = fields["type"], fields["expect"], fields.get("macos")
    if not isinstance(block, Mapping):
        return "missing or invalid field 'macos'"
    if expect.get("mode") not in EXPECT_MODES:
        return f"expect.mode must be one of {', '.join(EXPECT_MODES)}"
    if item_type in PAIR_TYPES and not (isinstance(expect.get("to_task"), str) and expect["to_task"]):
        return f"expect.to_task is required for a {item_type} item"
    if block.get("final_source") not in FINAL_SOURCES:
        return f"macos.final_source must be one of {', '.join(FINAL_SOURCES)}"
    replacement = block.get("voice_final", {})
    if not isinstance(replacement, Mapping) or not isinstance(replacement.get("expect", {}), Mapping):
        return "macos.voice_final must be an object with an optional expect object"
    selected = block["final_source"] == "voice_final"
    if selected and "expect" not in replacement:
        return "macos.voice_final.expect is required when final_source is voice_final"
    if item_type in PAIR_TYPES and (selected or "to_task" in replacement.get("expect", {})):
        if replacement["expect"].get("to_task") != expect["to_task"]:
            return "macos.voice_final.expect.to_task must equal expect.to_task"
    rule = REQUIRED_PROCESS.get(item_type)
    if rule and not (isinstance(block.get("process"), Mapping) and rule in block["process"]):
        return f"macos.process.{rule} is required for a {item_type} item"
    for event in fields["events"]:
        problem = _trigger_problem(event.get("trigger"))
        if problem:
            return problem
    return None
