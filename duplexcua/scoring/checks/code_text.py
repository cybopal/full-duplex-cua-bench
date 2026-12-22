"""Checks on the saved text of one project file of a code editor task.

Every function reads the file at ``path`` of the project folder with Unix line ends; a missing file is an
empty text. Patterns are regular expressions.
"""
from __future__ import annotations

import re
from typing import Any, Iterator, Mapping

from .code_workspace import file_text
from .registry import Check, check, register


@register("code.text_equals")
def text_equals(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the text, final line breaks aside, is one of ``alternatives`` and ends with at most one
    line break. Parameters: ``name``, ``path``, ``alternatives``."""
    text = file_text(state, params["path"])
    yield check(params["name"], text.rstrip("\n") in tuple(params["alternatives"]) and not text.endswith("\n\n"),
                {"actual": text})


def _line_matches(line: str, rule: Mapping[str, Any]) -> bool:
    if "pattern" in rule:
        return bool(re.match(rule["pattern"], line))
    return line == rule["equals"]


@register("code.text_lines")
def text_lines(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the text has exactly one line per rule of ``lines`` and every line meets its rule:
    ``{"equals": text}`` or ``{"pattern": regular expression matched from the start of the line}``.
    Parameters: ``name``, ``path``, ``lines``."""
    lines, rules = file_text(state, params["path"]).splitlines(), params["lines"]
    ok = len(lines) == len(rules) and all(_line_matches(line, rule) for line, rule in zip(lines, rules))
    yield check(params["name"], ok, {"lines": lines})


@register("code.text_matches")
def text_matches(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the whole text matches ``pattern``. Parameters: ``name``, ``path``, ``pattern``."""
    text = file_text(state, params["path"])
    yield check(params["name"], bool(re.fullmatch(params["pattern"], text)), {"actual": text})


@register("code.text_patterns")
def text_patterns(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the text meets every condition given.

    ``search``: patterns found somewhere; ``absent``: patterns found nowhere; ``counts``:
    ``[{"pattern", "count"}]``, patterns found exactly that often; ``contains``: lists of alternatives, of each
    list at least one is a substring. Parameters: ``name``, ``path`` and any of the four.
    """
    text = file_text(state, params["path"])
    ok = (all(re.search(pattern, text) for pattern in params.get("search", []))
          and not any(re.search(pattern, text) for pattern in params.get("absent", []))
          and all(len(re.findall(rule["pattern"], text)) == rule["count"] for rule in params.get("counts", []))
          and all(any(part in text for part in alternatives) for alternatives in params.get("contains", [])))
    yield check(params["name"], ok, {"text": text})
