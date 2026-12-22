"""Checks on the listing of a folder: the state holds the names under a field, the initial state the same."""
from __future__ import annotations

from typing import Any, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal
from .registry import Check, check, register
from .sections import initial_state

MAX_REPORTED = 5


@register("folder_listing.names_added")
def names_added(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> list[Check]:
    """``name``: the folder has its initial names, exactly one new name for each of ``added`` (equal in the name
    tier) and nothing else; no name in it equals one of ``forbidden``.

    Fails for lack of evidence when the folder was not listed before or after the trial. Parameters: ``listing``
    (the field), ``name``, ``added``; optionally ``forbidden`` and ``literal_separators`` (the separators in the
    names of ``added`` count).
    """
    name, field = params["name"], params["listing"]
    before, now = initial_state(state).get(field), state.get(field)
    if not isinstance(before, list) or not isinstance(now, list):
        return [{**check(name, False, f"{field} was not listed"), "evidence_missing": True}]
    new = list(now)
    for original in before:
        if original not in new:
            return [check(name, False, {"missing_original": original})]
        new.remove(original)
    for wanted in sorted(params["added"]):
        found = [other for other in new if name_equal(wanted, other, rules=MACOS_RULES,
                                                      literal_separators=bool(params.get("literal_separators")))]
        if len(found) != 1:
            return [check(name, False, {"target": wanted, "matches": found})]
        new.remove(found[0])
    unwanted = {other for other in now
                if any(name_equal(old, other, rules=MACOS_RULES) for old in params.get("forbidden", ()))}
    extra = sorted(set(new) | unwanted)
    return [check(name, not extra, {"extra": extra[:MAX_REPORTED]})]
