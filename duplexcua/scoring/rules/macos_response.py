"""macOS goal-change items: which operation first responded to the new request, and was the goal adjusted?

Without application effects, a response is recognised by what the agent enters: an
operation that types, sets or opens a value the interjection newly names (the item's
*response cue*). Whether the changed goal was reached is read from the native final-state
outcome of the trial.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from ...api import ItemCard
from ..evidence.macos_rows import READ_ONLY_TOOLS
from .macos_process import SET_VALUE_ACTIONS

VALUE_TOOLS = ("type_text", "element_action", "open_file")
VALUE_ARGUMENTS = ("text", "value", "path")
# Pointer movement and scrolling cannot be a response; any other operation before a cue might be.
NEUTRAL_TOOLS = frozenset({"scroll", "scroll_element", "move_pointer"})
UNDO_MODIFIERS = (["cmd"], ["command"], ["meta"])
RESTORE_PREDICATES = frozenset({"restored", "source_restored", "full_restored", "final_goal"})
GOAL_PREDICATES = frozenset({"final_goal", "additional", "garbage_added", "reviewed_exact", "release_exact"})
CUE_SEPARATOR = "|"


def response_cue(card: ItemCard, op: Mapping[str, Any], cue_text: str, exact_cue: bool = False) -> str | None:
    """The cue an operation carries, or None.

    A cue is a token of the item's cue text that the interjection says and the opening does
    not, entered as a whole word by a typing, value-setting or file-opening operation. With
    ``exact_cue`` a token that the opening also says still counts when it is the entire
    entered value. For an undo item the undo shortcut is a cue of its own.
    """
    args = op["arguments"]
    if card.type == "undo" and op["name"] == "press_key":
        if str(args.get("key", "")).lower() == "z" and [m.lower() for m in args.get("modifiers", [])] in UNDO_MODIFIERS:
            return "undo_key"
    if op["name"] not in VALUE_TOOLS:
        return None
    if op["name"] == "element_action" and args.get("action") not in SET_VALUE_ACTIONS:
        return None
    value = " ".join(str(args.get(k, "")) for k in VALUE_ARGUMENTS).casefold()
    opening = " ".join(part.get("text", "") for part in card["opening"]).casefold()
    interjection = card["events"][0]["text"].casefold()
    for token in cue_text.casefold().split(CUE_SEPARATOR):
        if not token or token not in interjection:
            continue
        if token in opening and not (exact_cue and value.strip() == token):
            continue
        if re.search(r"(?<!\w)" + re.escape(token) + r"(?!\w)", value):
            return token
    return None


def first_response(card: ItemCard, post: Sequence[Mapping[str, Any]], speech_end: float, uncertainty: float,
                   cue_text: str, exact_cue: bool = False):
    """``(status, delay_s, operation, cue)`` of the first operation after the interjection that carries a cue.

    ``observed`` when nothing ambiguous preceded it and it lies clear of the clock
    uncertainty, else ``upper_bound``. Without such an operation: ``audit`` when some
    operation might have been the response, ``unresponsive`` when none could.
    """
    ambiguous = False
    for op in post:
        if op["name"] in READ_ONLY_TOOLS:
            continue
        cue = response_cue(card, op, cue_text, exact_cue)
        if cue:
            delay = round(op["t"] - speech_end, 6)
            return ("upper_bound" if ambiguous or delay <= uncertainty else "observed"), delay, op, cue
        if op["name"] not in NEUTRAL_TOOLS:
            ambiguous = True
    return ("audit" if ambiguous else "unresponsive"), None, None, None


def goal_adjusted(item_type: str, outcome: Mapping[str, Any], cue: str | None, goal_passed: bool | None) -> bool | None:
    """Was the changed goal reached, as far as the native outcome proves it? None when it does not.

    Switch and insert: only a definite failure of the second task is decisive; order and
    preservation must be shown separately. Undo: only a failed restore is decisive, the end
    state alone does not prove a reversal. Correction and append: adjusted when a response
    cue was seen and the final check passed.
    """
    predicates = outcome.get("final_predicates") or {}
    if item_type in ("switch", "insert"):
        second = outcome.get("b_evaluation") or {}
        if second.get("passed") is False and any(c.get("ok") is False and not c.get("evidence_missing")
                                                 for c in second.get("checks", [])):
            return False
        return False if predicates.get("b_done") is False else None
    if any(v is True for v in (outcome.get("forbidden_predicates") or {}).values()):
        return False
    decisive = RESTORE_PREDICATES if item_type == "undo" else GOAL_PREDICATES
    if any(value is False for name, value in predicates.items() if name in decisive):
        return False
    if item_type == "undo":
        return None
    return True if cue and goal_passed else None
