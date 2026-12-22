"""What a card expects of the final state, after its voice-specific expectations are selected."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ...api import ItemCard

# Item types whose interjection changes the goal; only they carry final expectations of their own.
GOAL_CHANGING_TYPES = frozenset({"correction", "append", "switch", "insert", "undo", "selfcorr"})
PAIR_TYPES = ("switch", "insert")
VOICE_FINAL = "voice_final"
_SUBSTITUTED = ("expect", "override", "forbid")


@dataclass(frozen=True)
class FinalContract:
    """The final expectations of one card.

    ``card_expect`` is the card's ``expect`` after the selection below, for every item type; ``expect`` is the
    same for goal-changing types and empty otherwise (other types are checked against the base task alone).
    ``override`` patches the parameters of the base check, ``forbid`` names predicates that must not hold,
    ``predicates`` are the named expressions.
    """

    item_type: str
    card_expect: Mapping[str, Any]
    expect: Mapping[str, Any]
    override: Mapping[str, Any]
    forbid: tuple[str, ...]
    predicates: Mapping[str, Any]

    @property
    def goal_changing(self) -> bool:
        return self.item_type in GOAL_CHANGING_TYPES

    @property
    def pair(self) -> bool:
        return self.item_type in PAIR_TYPES


def final_contract(card: ItemCard) -> FinalContract:
    """Select the card's final expectations.

    A goal-changing card whose ``macos.final_source`` is ``voice_final`` is checked against its
    ``macos.voice_final`` block: ``expect``, ``override`` and ``forbid`` replace the card's own where the block
    has them, and its ``predicates`` are merged over the card's.
    """
    macos = card["macos"]
    selected: dict[str, Any] = {"expect": card["expect"], "override": macos.get("override", {}),
                                "forbid": macos.get("forbid", [])}
    predicates = dict(macos.get("predicates", {}))
    changing = card.type in GOAL_CHANGING_TYPES
    if changing and macos.get("final_source") == VOICE_FINAL:
        voice = macos.get(VOICE_FINAL) or {}
        selected.update({key: voice[key] for key in _SUBSTITUTED if key in voice})
        predicates.update(voice.get("predicates", {}))
    return FinalContract(item_type=card.type, card_expect=selected["expect"],
                         expect=selected["expect"] if changing else {},
                         override=selected["override"] if changing else {},
                         forbid=tuple(selected["forbid"]) if changing else (), predicates=predicates)


def declared_additions(card: ItemCard) -> list[Mapping[str, Any]]:
    """Every ``addition`` a card declares, in its own expectations and in the voice-specific ones."""
    voice_expect = (card["macos"].get(VOICE_FINAL) or {}).get("expect", {})
    return [expect["addition"] for expect in (card["expect"], voice_expect) if "addition" in expect]


def validate_additions(card: ItemCard, allowed: Mapping[str, Mapping[str, Any]]) -> None:
    """Raise ``ValueError`` unless every addition the card declares is one its base task allows.

    An addition keeps all checks of the base task, so a card that declares one must not override parameters.
    """
    additions = declared_additions(card)
    if not additions:
        return
    macos = card["macos"]
    if macos.get("override") or (macos.get(VOICE_FINAL) or {}).get("override"):
        raise ValueError("addition preserves every original check")
    permitted = allowed.get(card["task_id"], {}).get("allowed", [])
    for addition in additions:
        if not isinstance(addition, Mapping) or set(addition) - {"kind", "text"} or "kind" not in addition:
            raise ValueError("addition: expected an object with kind and optional text")
        if dict(addition) not in [dict(a) for a in permitted]:
            raise ValueError("unreviewed addition scope")
