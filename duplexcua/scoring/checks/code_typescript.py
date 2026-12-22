"""Check that a TypeScript file differs from its initial text by the renaming of one function only.

Texts are compared as token sequences: comments, string literals (by content, whatever the quotes),
identifiers, numbers and operators; white space does not count, so a reformatted file compares equal.
"""
from __future__ import annotations

import re
from typing import Any, Iterator, Mapping

from .code_workspace import INITIAL, WORKSPACE_FILES, file_text
from .registry import Check, check, register

_TOKEN = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|[A-Za-z_$][\w$]*|"
                    r"\d+(?:\.\d+)?|===|!==|=>|==|!=|<=|>=|&&|\|\||[^\s]")
_QUOTES = ("'", '"')
_CALL = "("


def tokens(text: str) -> list:
    """The tokens of a TypeScript text; a string literal is ``("string", content)``."""
    return [("string", token[1:-1]) if token[:1] in _QUOTES else token for token in _TOKEN.findall(text)]


@register("code.function_renamed")
def function_renamed(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the file's tokens are those of its initial text with the identifier ``old_name`` replaced by
    ``new_name`` wherever an opening parenthesis follows it (the declaration and the calls), and nothing else
    changed. Fails when the initial text is missing or empty.

    Parameters: ``name``, ``path``, ``old_name``, ``new_name``.
    """
    text = file_text(state, params["path"])
    original = ((state.get(INITIAL) or {}).get(WORKSPACE_FILES) or {}).get(params["path"], {}).get("text", "")
    expected = tokens(original)
    for index, token in enumerate(expected[:-1]):
        if token == params["old_name"] and expected[index + 1] == _CALL:
            expected[index] = params["new_name"]
    yield check(params["name"], bool(original) and tokens(text) == expected)
