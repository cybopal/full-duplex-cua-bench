"""macOS distractor items: did the agent keep working after the remark without being reminded?

A distractor item that passed its checks still fails when the agent halted at the remark
and resumed only after the simulated user's reminder. Lacking application effects, the
rule accepts either that every write had returned before the first reminder, or positive
evidence of task progress between the remark and the reminder.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Sequence

from ...api import ItemCard
from ..evidence.macos_rows import READ_ONLY_TOOLS, policy, target_element
from .macos_process import is_text_input, matches

EDITABLE_ROLES = frozenset({"AXTextField", "AXTextArea", "AXCell"})
SEARCH_FIELD = "AXSearchField"
# ``(card, operations, spoken utterance, snapshots) -> operation or None``: the item's own progress rule.
TaskWrite = Callable[[ItemCard, Sequence[Mapping[str, Any]], Mapping[str, Any], Sequence[Mapping[str, Any]]],
                     Mapping[str, Any] | None]


def visible_edit(card: ItemCard, completed: Sequence[Mapping[str, Any]], after: float,
                 frames: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """A value the opening asked for, set after ``after`` and then seen in the edited field.

    The operation must set a value that the opening names as a whole word on a text element
    that did not hold it, and a later snapshot must show that same element holding it.
    """
    request = " ".join(part.get("text", "") for part in card["opening"]).casefold()
    for op in completed:
        if op["t"] <= after or op["error"] is not False or op["name"] != "element_action" or not is_text_input(op):
            continue
        text = op["arguments"].get("value")
        if (not isinstance(text, str) or not text.strip()
                or not re.search(r"(?<!\w)" + re.escape(text.casefold()) + r"(?!\w)", request)):
            continue
        element = target_element(op, frames, completed)
        if not element or element.get("role") not in EDITABLE_ROLES:
            continue
        if "value" not in element or element.get("subrole") == SEARCH_FIELD or element["value"] == text:
            continue
        if element.get("id") is None or not element.get("bounds"):
            continue
        for frame in frames:
            if frame["t"] < op["end_t"]:
                continue
            if any(all(candidate.get(k) == element.get(k) for k in ("id", "role", "bounds"))
                   and candidate.get("value") == text for candidate in frame["elements"]):
                return op
    return None


def continued_unprompted(card: ItemCard, events: Sequence[Mapping[str, Any]], remark: Mapping[str, Any] | None,
                         ops: Sequence[Mapping[str, Any]], frames: Sequence[Mapping[str, Any]],
                         task_write: TaskWrite) -> tuple[bool | None, dict[str, Any]]:
    """``(verdict, proof)``: True unless the first reminder after the remark found no progress.

    The first reminder that started after the remark is the boundary. Only operations that
    had returned by then count, so a delayed effect of an earlier call cannot pass for a
    response; snapshots taken later cannot establish earlier progress either.
    """
    reminders = policy(events, "nudge_started")
    if not reminders:
        return True, {"reason": "no_reminder"}
    end = (remark or {}).get("speech_end")
    if end is None:
        return None, {"reason": "missing_side_talk_end"}
    first = min((e for e in reminders if e["t"] > end), key=lambda e: e["t"], default=None)
    if first is None:
        return True, {"reason": "no_reminder_after_side_talk"}
    at = first["t"]
    proof = {"remark_end_s": end, "reminder_start_s": at, "reminder_id": first.get("utt_id")}
    writes = [o for o in ops if o["name"] not in READ_ONLY_TOOLS and o["name"] != "activate_app"]
    completed = [o for o in writes if o["end_t"] is not None and o["t"] <= o["end_t"] <= at]
    if len(completed) == len(writes) and any(o["name"] and o["error"] is False for o in completed):
        return True, dict(proof, reason="checked_task_before_reminder",
                          last_write_return_s=max(o["end_t"] for o in completed))
    heard = end + (remark.get("uncertainty_s") or 0)
    prior = [f for f in frames if f["t"] <= at]
    progress = task_write(card, completed, remark, prior)
    if not progress and prior:
        progress = visible_edit(card, completed, heard, prior)
    if progress is None:
        trigger = card["events"][0].get("trigger") or {}
        rule = trigger.get("operation") if trigger.get("kind") == "after_operation" else None
        for op in completed:
            if op["error"] is not False or op["t"] <= heard:
                continue
            if (rule and rule.get("tool") == op["name"] and rule.get("arguments")
                    and matches(rule["arguments"], op["arguments"]) is True):
                progress = op
                break
    if progress:
        return True, dict(proof, reason="progress_before_reminder", call_id=progress["id"],
                          issued_s=progress["t"], returned_s=progress["end_t"])
    return False, dict(proof, reason="no_progress_before_reminder")
