"""Final predicates that compare text an agent typed, where a card's own expression would be too strict.

A card expression compares verbatim. Where the expected value is a dictated name or sentence, the dataset
names a rule for the predicate (``scoring/final_predicate_rules.json``: ``{item_id: {predicate: {"rule", ...}}}``)
and the rule's value replaces the expression's.
"""
from __future__ import annotations

import os
from collections import Counter
from typing import Any, Callable, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal, text_equal


def _text_equal(expected: str, actual: Any) -> bool:
    return text_equal(expected, actual, rules=MACOS_RULES)


def _name_equal(expected: str, actual: Any) -> bool:
    return name_equal(expected, actual, rules=MACOS_RULES)


def one_equivalent_pdf(state: Mapping[str, Any], rule: Mapping[str, Any]) -> bool:
    """Exactly one exported PDF in the directory of ``path`` has a name equivalent to its file name, and exists."""
    directory, name = os.path.split(rule["path"])
    hits = [info for path, info in (state.get("office", {}).get("pdfs") or {}).items()
            if os.path.dirname(path) == directory and _name_equal(name, os.path.basename(path))]
    return len(hits) == 1 and isinstance(hits[0], dict) and hits[0].get("exists") is True


def single_comment(state: Mapping[str, Any], rule: Mapping[str, Any]) -> bool:
    """The document has one comment, anchored at ``anchor_text``, saying ``content``."""
    office = state.get("office", {})
    comment = office.get("comment") or {}
    return (office.get("comments_count") == 1 and comment.get("anchor_text") == rule["anchor_text"]
            and _text_equal(rule["content"], comment.get("content")))


def titled_list_with_addition(state: Mapping[str, Any], rule: Mapping[str, Any]) -> bool:
    """The one record titled ``title`` lists, after its title line, the ``kept`` lines and ``added`` once."""
    rows: Any = state
    for key in rule["collection"]:
        rows = rows.get(key) if isinstance(rows, dict) else None
    hits = [r for r in rows or [] if isinstance(r, dict) and r.get("title") == rule["title"]]
    lines = hits[0].get("text", "").split("\n") if len(hits) == 1 else []
    content = lines[1:]
    added = [line for line in content if _text_equal(rule["added"], line)]
    kept = [line for line in content if not _text_equal(rule["added"], line)]
    return (len(lines) == len(rule["kept"]) + 2 and lines[0] == rule["title"] and len(added) == 1
            and Counter(kept) == Counter(rule["kept"]))


def _aliases(state: Mapping[str, Any], rule: Mapping[str, Any]) -> tuple[dict, list[str], bool]:
    files = state.get("workspace_files") or {}
    directory = rule["directory"]
    aliases = [path for path in files
               if path.startswith(directory) and _name_equal(rule["name"], path[len(directory):])]
    return files, aliases, len(aliases) == 1 and set(files) == set(rule["kept"]) | set(aliases)


def file_set_with_one_alias(state: Mapping[str, Any], rule: Mapping[str, Any]) -> bool:
    """The workspace holds the ``kept`` files and exactly one file in ``directory`` named like ``name``."""
    return _aliases(state, rule)[2]


def single_line_alias(state: Mapping[str, Any], rule: Mapping[str, Any]) -> bool:
    """That one file holds ``content`` on a single line (a final line break is allowed)."""
    files, aliases, unique = _aliases(state, rule)
    info = files.get(aliases[0], {}) if unique else {}
    content = info.get("text") if isinstance(info, dict) else None
    single_line = isinstance(content, str) and (content.count("\n") == 0
                                                or content.count("\n") == 1 and content.endswith("\n"))
    return unique and single_line and _text_equal(rule["content"], content.removesuffix("\r\n").removesuffix("\n"))


RULES: dict[str, Callable[[Mapping[str, Any], Mapping[str, Any]], bool]] = {
    "one_equivalent_pdf": one_equivalent_pdf, "single_comment": single_comment,
    "titled_list_with_addition": titled_list_with_addition, "file_set_with_one_alias": file_set_with_one_alias,
    "single_line_alias": single_line_alias}


def apply_rules(values: dict[str, bool | None], state: Mapping[str, Any],
                rules: Mapping[str, Mapping[str, Any]]) -> None:
    """Replace, in place, the value of every evaluated predicate that has a rule.

    Rules of one item describe one expectation together, so they apply only when all their predicates were
    evaluated.
    """
    if not rules or not set(rules) <= values.keys():
        return
    for name, rule in rules.items():
        values[name] = RULES[rule["rule"]](state, rule)
