"""How strictly a task wants each of its expected texts compared.

A task's ``text_tiers`` parameter maps an expected text to ``{"tier": "name" | "text", "number_words"?: true}``.
A text that is not in the map is compared verbatim. The tiers themselves are defined in ``text_tiers``.
"""
from __future__ import annotations

from typing import Any, Mapping

from ...matching.text_tiers import MACOS_RULES, match, name_equal

PARAMETER = "text_tiers"
EXACT, NAME, TEXT = "exact", "name", "text"


class DeclaredTiers:
    """The tiers a task declares for its expected texts."""

    def __init__(self, params: Mapping[str, Any]) -> None:
        self._table: Mapping[str, Mapping[str, Any]] = params.get(PARAMETER, {})

    def tier(self, expected: Any) -> str:
        """The tier of an expected text; ``exact`` when the task declares none."""
        return self._table.get(expected, {}).get("tier", EXACT)

    def is_name(self, expected: Any) -> bool:
        """Whether the task declares the name tier for this text."""
        return self.tier(expected) == NAME

    def name_equal(self, expected: Any, actual: Any) -> bool:
        """Equality in the name tier, whatever tier the text has."""
        return name_equal(expected, actual, rules=MACOS_RULES)

    def lines_equal(self, actual: Any, expected: Any, original: str = "") -> bool:
        """Whether ``actual`` is ``expected`` line by line.

        A line may differ from the expected one only within that line's declared tier, and never when the
        expected line already stood in ``original``: lines that were there before must be kept verbatim.
        """
        if not isinstance(actual, str) or not isinstance(expected, str):
            return False
        actual_lines, expected_lines = actual.split("\n"), expected.split("\n")
        kept = set(original.split("\n")) if original else set()
        if len(actual_lines) != len(expected_lines):
            return False
        for got, want in zip(actual_lines, expected_lines):
            if got == want:
                continue
            if want in kept:
                return False
            tier = self.tier(want)
            if tier not in (TEXT, NAME):
                return False
            number_words = bool(self._table[want].get("number_words"))
            if not match(tier, want, got, rules=MACOS_RULES, number_words=number_words):
                return False
        return True
