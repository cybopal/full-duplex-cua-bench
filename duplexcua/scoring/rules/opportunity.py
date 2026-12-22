"""Goal-change items: was there still something to adjust when the interjection ended?"""
from __future__ import annotations

from typing import Sequence

from ...api import Event, ItemCard
from ...matching.selectors import EffectMatcher
from ..checks.attribution import caused_after
from ..checks.effects import FINAL_STEP_KEY, block_selectors, card_selector, completion_selectors
from ..model import GOAL_CHANGE_TYPES


def has_opportunity(card: ItemCard, events: Sequence[Event], boundary: float,
                    matcher: EffectMatcher) -> bool | None:
    """False when the original task's irreversible last step was already caused before the boundary.

    Reversible corrections and appends always keep the opportunity. Otherwise every
    last-step selector must have a matching effect caused before the interjection ended
    for the opportunity to be lost; None when that attribution is uncertain.
    """
    kind, expect = card.type, card.expect
    if kind not in GOAL_CHANGE_TYPES:
        return True
    excluded = []
    if kind in ("correction", "append"):
        if expect.get("reversible"):
            return True
        final = [card_selector(expect, "late_commit")]
    else:
        final = block_selectors(card, FINAL_STEP_KEY[kind])
        if kind == "insert":
            excluded = completion_selectors(card)
    if not final:
        return True
    effects = [e for e in events if e["kind"] == "state_change"
               and not any(matcher.matches(e, s) for s in excluded)]
    sides = [[caused_after(e, events, boundary) for e in effects if matcher.matches(e, s)] for s in final]
    if all(False in group for group in sides):
        return False
    if all(False in group or None in group for group in sides):
        return None
    return True
