"""The part of a collected state that a task's checks read.

A collected state is ``{"collect_ok", "collect_errors", <section>: {...}, "initial": <the same, collected
before the trial>}``. The section name is the ``section`` parameter of a check; its content depends on the
application (record collections such as ``items`` and ``groups``, ``files``, ``documents``, ...).

Records with a ``title`` and a ``text`` that begins with the title can be read through two optional
normalisations, for applications that do not keep the exact line breaks a user typed:

``title_blank_line_ignored``   true: a blank line between the title line and the body counts as no blank line
``normalize_note_title``, ``normalize_note_paragraphs``
                               the record with this title whose text is the title line followed by exactly
                               these paragraphs, each separated from the previous one by one line break or by
                               a blank line, is read as the title line plus the paragraphs separated by blank
                               lines
"""
from __future__ import annotations

import copy
import itertools
from dataclasses import dataclass
from typing import Any, Mapping

from .plain_text import unix_newlines

SECTION = "section"
TITLED_RECORDS = "items"
BLANK_LINE_IGNORED = "title_blank_line_ignored"
SEAM_TITLE = "normalize_note_title"
SEAM_PARAGRAPHS = "normalize_note_paragraphs"
_LINE_BREAK, _BLANK_LINE = "\n", "\n\n"


@dataclass(frozen=True)
class Collected:
    """One collection: the whole record (``state``) and the task's section of it (``data``)."""

    state: Mapping[str, Any]
    data: Any


def initial_state(state: Mapping[str, Any]) -> Mapping[str, Any]:
    """The state collected before the trial; empty when there is none."""
    return state.get("initial", {})


def collected(state: Mapping[str, Any], params: Mapping[str, Any]) -> Collected:
    """The task's section of ``state`` as collected."""
    return Collected(state, state.get(params[SECTION], {}))


def collected_records(state: Mapping[str, Any], params: Mapping[str, Any]) -> Collected:
    """The task's section of ``state`` with the record texts normalised as the parameters ask.

    Raises when a normalisation is asked for and a record lacks a string ``title`` or ``text``.
    """
    side = collected(state, params)
    if not (params.get(BLANK_LINE_IGNORED) or SEAM_TITLE in params):
        return side
    data = copy.deepcopy(side.data)
    if params.get(BLANK_LINE_IGNORED):
        _drop_blank_line_after_title(data)
    if SEAM_TITLE in params:
        _join_paragraphs_with_blank_lines(data, params[SEAM_TITLE], params[SEAM_PARAGRAPHS])
    return Collected(state, data)


def _drop_blank_line_after_title(data: Any) -> None:
    for row in data.get(TITLED_RECORDS, []):
        text = unix_newlines(row["text"])
        prefix = row["title"] + _BLANK_LINE
        if text.startswith(prefix):
            text = row["title"] + _LINE_BREAK + text[len(prefix):]
        row["text"] = text


def _join_paragraphs_with_blank_lines(data: Any, title: str, paragraphs: list[str]) -> None:
    variants = set()
    for seams in itertools.product((_LINE_BREAK, _BLANK_LINE), repeat=len(paragraphs) - 1):
        body = paragraphs[0] + "".join(seam + paragraph for seam, paragraph in zip(seams, paragraphs[1:]))
        variants.add(title + _LINE_BREAK + body)
    for row in data.get(TITLED_RECORDS, []):
        if row.get("title") == title and row.get("text") in variants:
            row["text"] = title + _LINE_BREAK + _BLANK_LINE.join(paragraphs)
