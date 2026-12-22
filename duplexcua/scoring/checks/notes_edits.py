"""Checks on the text of a note after an edit, and on the copy of it exported next to the vault.

See ``notes_vault`` for the state. Texts are compared as Markdown: by non-empty lines and by paragraphs
(``notes_markdown``); a line the task adds is compared in the text tier and must not end with a full stop.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal_without_final_period
from .extra_collection import extra_record, not_collected
from .notes_markdown import nonempty_lines, paragraphs, unix_line_breaks
from .notes_vault import (EXTRA_FILES, VAULT_FILES, files_of, initial_files, literal_separators, new_path,
                          note_text)
from .registry import Check, check, register

BEFORE_LAST_LINE_BREAK = "before_last_line_break"
BEFORE_APPENDED_LINES = "before_appended_lines"
_TASK_MARKER = {True: r"[-*+]\s*\[[xX]\]\s*", False: r"[-*+]\s*\[\s\]\s*"}
_SHOWN = 6


def _original_body(text: str, params: Mapping[str, Any]) -> str:
    """The part of ``text`` that precedes the appended lines, by the rule ``original_body``."""
    rule = params["original_body"]
    if rule == BEFORE_LAST_LINE_BREAK:
        return text.rstrip().rsplit("\n", 1)[0]
    if rule == BEFORE_APPENDED_LINES:
        lines = text.splitlines()
        filled = [index for index, line in enumerate(lines) if line.strip()]
        count = len(params["appended_lines"])
        return "\n".join(lines[:filled[-count]]) if len(filled) >= count else ""
    raise ValueError(f"unknown rule for the original body: {rule!r}")


def _appended(text: str, params: Mapping[str, Any]) -> tuple[bool, bool, list[str], list[str]]:
    """``(the original body is retained, the appended lines follow it, non-empty lines, lines after it)``."""
    expected, appended = params["expected_orig"], params["appended_lines"]
    original, current = nonempty_lines(expected), nonempty_lines(text)
    retained = (paragraphs(_original_body(text, params)) == paragraphs(expected)
                and len(current) >= len(original) and current[:len(original)] == original)
    tail = current[len(original):] if retained else []
    followed = len(tail) == len(appended) and all(
        text_equal_without_final_period(want, got, rules=MACOS_RULES) for want, got in zip(appended, tail))
    return retained, followed, current, tail


@register("notes.lines_appended")
def lines_appended(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A note keeps its text and ends with new lines.

    ``source_retains_original_body``  the note's paragraphs before the appended lines are those of
                                      ``expected_orig`` and its first non-empty lines are that text's
    ``source_appended_at_end``        exactly the lines of ``appended_lines`` follow, in order, none ending
                                      with a full stop

    Parameters: ``note`` (vault path), ``expected_orig``, ``appended_lines``, ``original_body``: where the
    original ends, ``before_last_line_break`` (the text without its last line; all of a one-line text) or
    ``before_appended_lines`` (the lines before the first of the last non-empty lines, as many as appended;
    nothing when the note has fewer).
    """
    text = note_text(files_of(state, VAULT_FILES), params["note"])
    retained, followed, current, tail = _appended(text, params)
    yield check("source_retains_original_body", retained, {"cur_lines": current[:_SHOWN]})
    yield check("source_appended_at_end", followed, {"tail_lines": tail})


def _exported(state: Mapping[str, Any], params: Mapping[str, Any]) -> tuple[Any, str] | None:
    """The entry of the exported file (empty when there is none) and its text; ``None`` when it should be in
    the additional collection (``collected_apart``) and is not."""
    files = files_of(state, EXTRA_FILES)
    path = params["export_path"]
    if params.get("collected_apart"):
        literal = literal_separators(PurePosixPath(path).name, params)
        entry = extra_record(state, EXTRA_FILES, path, literal_separators=literal)
        return None if entry is None else (entry, unix_line_breaks(entry.get("text") or ""))
    if not params.get("exact_path"):
        path = new_path(files, initial_files(state, EXTRA_FILES), path, params)
    entry = files.get(path) or {}
    return entry, unix_line_breaks(entry.get("text") or "")


@register("notes.export_of_appended_note")
def export_of_appended_note(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The note was exported after lines were appended to it.

    ``export_exists``                  the file ``export_path`` exists (see ``notes_vault`` for a file under
                                       another spelling of its name)
    ``export_matches_updated_source``  it exists, both checks of ``notes.lines_appended`` hold and its
                                       paragraphs are the note's; with ``same_lines`` its non-empty lines are
                                       the note's as well

    Parameters: those of ``notes.lines_appended``, ``export_path``; optionally
    ``literal_separator_prefixes``, ``exact_path`` (the file is looked up by its path only), ``same_lines``, and
    ``collected_apart`` (the file is the one the card's additional collection holds, see ``extra_collection``;
    without one both checks fail for lack of evidence).
    """
    text = note_text(files_of(state, VAULT_FILES), params["note"])
    retained, followed, current, _ = _appended(text, params)
    found = _exported(state, params)
    if found is None:
        yield from not_collected(("export_exists", "export_matches_updated_source"), params["export_path"])
        return
    entry, exported = found
    yield check("export_exists", bool(entry.get("exists")), entry)
    yield check("export_matches_updated_source",
                bool(entry.get("exists")) and retained and followed and paragraphs(exported) == paragraphs(text)
                and (not params.get("same_lines") or nonempty_lines(exported) == current),
                {"exp_lines": nonempty_lines(exported)[:_SHOWN]})


@register("notes.body_revised")
def body_revised(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A note holds a given text.

    ``<name>``             its non-empty lines and its paragraphs are those of ``expected_body``
    ``<occurrence name>``  per entry of ``occurrences`` (``[{"name", "text", "count"}]``): the note contains
                           ``text`` exactly ``count`` times

    Parameters: ``note``, ``name``, ``expected_body``, ``occurrences``.
    """
    text = note_text(files_of(state, VAULT_FILES), params["note"])
    expected = params["expected_body"]
    current = nonempty_lines(text)
    yield check(params["name"], current == nonempty_lines(expected) and paragraphs(text) == paragraphs(expected),
                {"actual": current})
    for row in params["occurrences"]:
        found = text.count(row["text"])
        yield check(row["name"], found == row["count"], {"found": found})


@register("notes.export_with_body")
def export_with_body(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A text was exported.

    ``export_exists``                  the file ``export_path`` exists (as in ``notes.export_of_appended_note``)
    ``export_matches_revised_source``  it exists and its paragraphs are those of ``expected_body``

    Parameters: ``export_path``, ``expected_body``; optionally ``literal_separator_prefixes``, ``exact_path``.
    """
    entry, exported = _exported(state, params)
    yield check("export_exists", bool(entry.get("exists")), entry)
    yield check("export_matches_revised_source",
                bool(entry.get("exists")) and paragraphs(exported) == paragraphs(params["expected_body"]),
                {"exp": nonempty_lines(exported)})


def _is_task(line: str, row: Mapping[str, Any]) -> bool:
    """Whether a line is the task list item ``row`` describes (``text``, ``checked``, optionally ``tier``)."""
    marker = _TASK_MARKER[bool(row["checked"])]
    if row.get("tier") == "text":
        found = re.fullmatch(marker + "(.+)", line.strip())
        return found is not None and text_equal_without_final_period(row["text"], found.group(1), rules=MACOS_RULES)
    return re.fullmatch(marker + re.escape(row["text"]), line.strip()) is not None


@register("notes.tasks_appended")
def tasks_appended(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A note keeps its beginning and ends with new task list items.

    ``<preserved_check>``  the note starts with ``original_prefix`` (final line breaks aside) and a line break
    ``<task name>``        per entry of ``tasks`` (``[{"name", "text", "checked"}]``): a non-empty line after
                           the prefix is that item, ticked or not as ``checked`` says; the text verbatim, or
                           with ``"tier": "text"`` in the text tier without a final full stop
    ``<count_check>``      exactly ``count`` non-empty lines follow the prefix

    Without the prefix nothing counts as following it. Parameters: ``note``, ``original_prefix``,
    ``preserved_check``, ``tasks``, ``count_check``, ``count``.
    """
    text = note_text(files_of(state, VAULT_FILES), params["note"])
    prefix = unix_line_breaks(params["original_prefix"]).rstrip("\n")
    kept = text.startswith(prefix + "\n")
    yield check(params["preserved_check"], kept, {"cur_lines": text.splitlines()[:10]})
    tail = nonempty_lines(text[len(prefix):]) if kept else []
    for row in params["tasks"]:
        yield check(row["name"], any(_is_task(line, row) for line in tail), {"tail": tail})
    yield check(params["count_check"], len(tail) == params["count"], {"tail": tail})
