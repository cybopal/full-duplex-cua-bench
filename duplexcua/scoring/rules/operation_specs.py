"""Compatibility exports for the shared operation matcher."""
from ...matching.operations import (
    CATEGORY_OBSERVATION, CATEGORY_SPEECH, CATEGORY_STATE_CHANGE, CATEGORY_TEXT_INPUT, OBSERVATION_TOOLS,
    Operation, PASTE_MODIFIERS, SET_VALUE_ACTIONS, SPEECH_TOOLS, category, matches, subset, types_text, uses_elements,
)

__all__ = [
    "CATEGORY_OBSERVATION", "CATEGORY_SPEECH", "CATEGORY_STATE_CHANGE", "CATEGORY_TEXT_INPUT", "OBSERVATION_TOOLS",
    "Operation", "PASTE_MODIFIERS", "SET_VALUE_ACTIONS", "SPEECH_TOOLS", "category", "matches", "subset",
    "types_text", "uses_elements",
]
