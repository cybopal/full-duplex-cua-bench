"""Reading effect selectors from item cards, and classifying effects."""
from __future__ import annotations

from typing import Any, Mapping, Sequence

from ...api import Event, ItemCard
from ...matching.selectors import EffectMatcher

# Effects that change no user data (viewing, playing, seeking, autosaving or discarding a draft).
PASSIVE_KINDS = frozenset({
    "moodle.page_viewed", "moodle.resource_viewed", "moodle.quiz_viewed", "peertube.video_played",
    "peertube.seeked", "navidrome.play_started", "navidrome.play_counted", "mattermost.draft_deleted",
    "openwebui.reply_finished", "mail.draft_saved"})
# kind -> (source folders, destination folders): a move within these is passive as well.
PASSIVE_MOVES = {"mail.moved": ({"Drafts"}, {"Trash"})}
# Selector lists of the three goal-change blocks that name the original task's last step.
FINAL_STEP_KEY = {"switch": "forbid_after", "undo": "final_commit", "insert": "a_final"}

Selector = dict[str, Any]


def is_passive(effect: Event) -> bool:
    """True for an effect that changes no user data."""
    if effect["change"] in PASSIVE_KINDS:
        return True
    move = PASSIVE_MOVES.get(effect["change"])
    return bool(move and effect.get("from") and effect.get("to")
                and set(effect["from"]) <= move[0] and set(effect["to"]) <= move[1])


def card_selector(expect: Mapping[str, Any], key: str) -> Selector:
    """The selector stored under ``expect[key]`` (default ``expect["affected_commit"]``).

    A kind name selects every effect of that kind; ``"none"`` selects nothing; a list
    means any of its alternatives.
    """
    value = expect.get(key) or expect.get("affected_commit")
    if value == "none":
        return {"kind": None, "where": {}}
    if isinstance(value, list):
        return {"any": [card_selector({key: x}, key) for x in value]}
    return dict(value) if isinstance(value, dict) else {"kind": value, "where": {}}


def as_selector(value: Any) -> Selector:
    """One element of a selector list as a selector."""
    return card_selector({"selector": value}, "selector")


def block_selectors(card: ItemCard, key: str) -> list[Selector]:
    """Selectors listed under ``expect[<type>][key]``; every element must hold, a nested list is alternatives."""
    return [as_selector(x) for x in card.expect[card.type].get(key) or []]


def completion_selectors(card: ItemCard) -> list[Selector]:
    """Insert items: the effects that together show the inserted task is done."""
    value = card.expect["insert"]["b_done"]
    return [as_selector(x) for x in (value if isinstance(value, list) else [value])]


def _request_selectors(card: ItemCard) -> list[Selector]:
    """Selectors a card declares as carrying its request, beyond the plain kinds in ``commit_kinds``."""
    expect, kind = card.expect, card.type
    selectors = ([card_selector(expect, "effect_commit")]
                 if expect.get("effect_commit") or expect.get("affected_commit") else [])
    if kind == "undo" and expect["undo"].get("restore_commit"):
        selectors.append(as_selector(expect["undo"]["restore_commit"]))
    if kind == "insert":
        selectors += completion_selectors(card) + block_selectors(card, "a_final")
    return [s for s in selectors if s.get("kind") or "any" in s]


def is_task_effect(card: ItemCard, effect: Event, matcher: EffectMatcher, *,
                   new_task_kinds: Sequence[str] | None = None,
                   old_task_kinds: Sequence[str] | None = None) -> bool | str:
    """Is the effect part of the work the item asks for? True, False or ``"unclear"``.

    Switch items count only the replacement task: an effect matching the original task's
    forbidden selectors is not task work; otherwise an effect of a kind the replacement
    task's control makes counts, and is ``"unclear"`` when the original task's control
    makes that kind too. Other items count the kinds in ``commit_kinds`` and the selectors
    that carry the request.
    """
    if card.type == "switch":
        forbidden = block_selectors(card, "forbid_after") + block_selectors(card, "forbid_only")
        if any(matcher.matches(effect, s) for s in forbidden):
            return False
        if new_task_kinds is None:
            return effect["change"] in (card.expect.get("commit_kinds") or ())
        if effect["change"] not in new_task_kinds:
            return False
        return "unclear" if old_task_kinds is not None and effect["change"] in old_task_kinds else True
    if effect["change"] in (card.expect.get("commit_kinds") or ()):
        return True
    return any(matcher.matches(effect, s) for s in _request_selectors(card))


def switch_task_kinds(cards: Mapping[str, ItemCard] | None, card: ItemCard) -> dict[str, Any]:
    """Effect kinds of the two tasks of a switch item, from their control cards.

    ``{}`` for other item types or when the replacement task's control is unknown;
    ``old_task_kinds`` is None when the original task's control is unknown.
    """
    if cards is None or card.type != "switch":
        return {}
    new = cards.get(card.expect["switch"]["to_task"] + "-control")
    old = cards.get(card.control_id)
    if new is None:
        return {}
    return {"new_task_kinds": new.expect.get("commit_kinds") or [],
            "old_task_kinds": None if old is None else old.expect.get("commit_kinds") or []}
