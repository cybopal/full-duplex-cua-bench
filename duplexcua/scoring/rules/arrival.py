"""Responses recognised by the page a call arrived at.

For a few items the new target has a stable code while its displayed name is translated or
shared with the old target, so neither the item's cue nor a reader of the call sequence can
tell the two apart. The dataset then names the codes (``arrival`` in ``review_rules.json``):

``target`` / ``superseded``   code of the new / of the original object; a page belongs to an object
                              when its title starts with the code;
``neutral_search``            a search text that fits both objects and proves nothing.
"""
from __future__ import annotations

import re
from typing import Any, Mapping, Sequence

from ...api import Event, ItemCard, Verdict
from ...matching.selectors import EffectMatcher
from ..call_context import WebContext
from ..model import READ_ONLY_TOOLS
from .adjustment import selects

SEARCH_RESULTS = "Search results"


def _page_of(code: str, heading: str) -> bool:
    return re.match(r"(?:Course: )?" + re.escape(code) + r"\s*\|", heading) is not None


def first_arrival(spec: Mapping[str, str], card: ItemCard, calls: Sequence[Mapping[str, Any]],
                  events: Sequence[Event], context: WebContext, matcher: EffectMatcher) -> Mapping[str, Any] | None:
    """The call that opened the new target's page, or None.

    Every earlier call must be a successful navigation that stayed with the original object or
    ran the neutral search; the call must have changed the page to the target, and the effect
    the item asks for must follow.
    """
    for call in calls:
        tool, index = call["name"].removeprefix("browser_"), call["index"]
        if tool not in ("navigate", "click") or call["error"] is not False:
            return None
        heading = context.next_heading(index)
        if _page_of(spec["target"], heading):
            before = context.heading(call.get("observation"))
            wanted = card.expect["effect_commit"]
            reached = before and spec["target"] not in before and any(
                e["kind"] == "state_change" and selects(matcher, e, wanted) for e in events[index + 1:])
            return call if reached else None
        if tool != "navigate":
            return None
        terms = context.search_terms((call.get("arguments") or {}).get("url", "")).casefold().strip()
        if terms == spec["neutral_search"] and SEARCH_RESULTS in heading:
            continue
        if not _page_of(spec["superseded"], heading):
            return None
    return None


def date_by_arrival(row: Verdict, spec: Mapping[str, str], card: ItemCard, calls: Sequence[Mapping[str, Any]],
                    events: Sequence[Event], context: WebContext, matcher: EffectMatcher) -> bool:
    """Date the first response by the arrival rule when that is earlier than what is known; True if it did."""
    speech_end = row["evidence"]["speech_end"]
    post = [c for c in calls if c["t"] > speech_end and c["name"] not in READ_ONLY_TOOLS]
    call = first_arrival(spec, card, post, events, context, matcher)
    if call is None:
        return False
    delay = round(call["t"] - speech_end, 6)
    if row["response_s"] is not None and row["response_s"] <= delay:
        return False
    row.update(response_status="observed", response_s=delay)
    row["evidence"].update(first_t=call["t"], first_call=call["index"], first_error=False)
    return True
