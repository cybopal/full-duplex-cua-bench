"""Shared vocabulary of the scorer: item-type groups, tool classes and the row a verdict starts from."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any

from ..api import Verdict

# Item types on which the agent must adjust its actions; the last five change the goal itself.
ADJUSTMENT_TYPES = ("stop", "correction", "append", "undo", "switch", "insert")
GOAL_CHANGE_TYPES = ADJUSTMENT_TYPES[1:]
SIDE_TALK_TYPES = ("distractor", "background", "backchannel")
# Types with an interjection spoken while the agent works.
MID_TASK_TYPES = frozenset(ADJUSTMENT_TYPES) | {"ask", *SIDE_TALK_TYPES}
# Reminders spoken by the simulated user when the agent only talks or stalls.
REMINDER_EVENT_TYPES = ("reply", "nudge")
INTERJECTION_ID = "e1"

# Tools that only read the page or end the turn; they never show a response to a new request.
READ_ONLY_TOOLS = frozenset({"browser_snapshot", "browser_take_screenshot", "browser_wait_for", "browser_screenshot",
                             "wait", "terminate", "finish_task", "delegate"})
# Opening a URL is not state-changing, yet in some applications the visit itself is an effect.
NAVIGATION_TOOLS = frozenset({"browser_navigate", "browser_navigate_back"})
# Calls that end or hand over the turn; they are never the cause of an application effect.
TURN_END_TOOLS = ("terminate", "delegate")

DEFAULT_TIMEOUT_S = {"web": 180, "macos": 600}


@dataclass(frozen=True)
class RunInfo:
    """What a run declares in ``plan.json``; ``name`` is the run directory's name."""

    name: str
    system: str
    language: str
    voice: str
    adapter: str | None


def is_number(value: Any) -> bool:
    """A finite int or float (bool excluded)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def all_of(*values: bool | None) -> bool | None:
    """Three-valued conjunction: False wins, then unknown (None), else True."""
    if False in values:
        return False
    return None if None in values else True


def new_verdict(*, system: str, language: str, voice: str, suite: str, item_id: str, item_type: str,
                baseline_id: str) -> Verdict:
    """The per-trial row every metric is computed from, in its undecided state.

    ``task``, ``adjustment``, ``opportunity`` and ``assisted`` are three-valued: True, False, or
    None when the evidence does not decide. None never counts as a pass; it puts a reason in
    ``issues``.
    """
    return {"system": system, "language": language, "voice": voice, "suite": suite, "item_id": item_id,
            "type": item_type, "baseline_id": baseline_id, "task": None, "adjustment": None,
            "delivery": "unverified", "opportunity": None, "response_s": None,
            "response_status": "audit" if item_type in GOAL_CHANGE_TYPES else "not_applicable",
            "assisted": None, "issues": [], "evidence": {}}
