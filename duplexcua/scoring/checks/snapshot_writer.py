"""Checks on text documents collected as snapshots.

A text document snapshot is ``{"kind", "body", "paragraphs", "tables", "bookmarks", "fields", "page", ...}``:

``body``         the body elements in order: ``{"text"}`` for a paragraph, ``{"table": true}`` for a table
``paragraphs``   ``[{"text", "runs": [{"text", ...}], ...}]``
``tables``       ``[{"rows", "cols", "cells": {"A1": text}, "repeat", "header_count"}]``
``bookmarks``    ``{name: text the bookmark spans}``; ``bookmark_paragraphs`` gives, where collected, the
                 paragraph a bookmark without a span lies in
``fields``       the text fields; a cross-reference has ``SourceName``, ``ReferenceFieldSource``,
                 ``ReferenceFieldPart``, the text before it in its paragraph (``prefix``) and what it
                 displays (``presentation``)
``page``         the page style: ``Width``, ``Height``, margins (1/100 mm) and ``IsLandscape``

Every function audits the saved documents as ``snapshot_documents`` describes and adds the
``source_preservation:<path>`` checks. A collected file may carry ``pdf``: ``[{"text", "width", "height"}]``
per page, sizes in points.
"""
from __future__ import annotations

import copy
import re
from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, name_equal, text_equal
from .registry import Check, register
from .snapshot_documents import Finding, document_checks, finding, preserved, single_spaced, without

DOCUMENT_PRESERVED = "document_preserved"
_MARGINS = ("LeftMargin", "RightMargin", "TopMargin", "BottomMargin")
_HEADER_ROW = 1
_COLUMN_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_EMPTY_PARAGRAPH = {"text": ""}
_TABLE_ELEMENT = {"table": True}
# Cross-reference fields: the source is a bookmark; the part shown is its page number (plain or styled).
_BOOKMARK_SOURCE = 2
_PAGE_PARTS = (0, 4)
_TABLE_PARTS = ("body", "paragraphs", "tables", "page", "bookmarks", "fields")
_KEPT_WITH_TABLE = ("page", "bookmarks", "fields")
_PAGE_NUMBER = re.compile(r"\d+")


def _table_audit(saved: Any, original: Any, data: Mapping[str, Any],
                 params: Mapping[str, Any]) -> Iterator[Finding]:
    tables = saved["tables"]
    table = tables[-1] if tables else {}
    headers, rows, columns = params["headers"], params["table_rows"], params["table_columns"]
    if (not isinstance(headers, (list, tuple)) or len(headers) != columns
            or any(not isinstance(header, str) or not header.strip() for header in headers)):
        raise ValueError("headers: expected one non-blank text per table column")
    wanted = {f"{letter}{row}": (row, headers[index] if row == _HEADER_ROW else "")
              for row in range(1, rows + 1) for index, letter in enumerate(_COLUMN_LETTERS[:columns])}
    cells = table.get("cells") or {}
    filled = set(cells) == set(wanted) and all(
        text_equal(text, cells[address], rules=MACOS_RULES) if row == _HEADER_ROW else cells[address] == text
        for address, (row, text) in wanted.items())
    yield finding("table_dimensions_and_contents",
                  len(tables) == len(original["tables"]) + 1 and table.get("rows") == rows
                  and table.get("cols") == columns and filled)
    yield finding("repeating_header", table.get("repeat") is True and table.get("header_count") == 1)
    body, body_before = saved["body"], original["body"]
    added = body[len(body_before):]
    at_end = (body[:len(body_before)] == body_before
              and [element for element in added if element != _EMPTY_PARAGRAPH] == [_TABLE_ELEMENT])
    yield finding("table_at_end", at_end)
    paragraphs = [p for p in saved["paragraphs"] if p["text"]]
    paragraphs_before = [p for p in original["paragraphs"] if p["text"]]
    yield preserved(DOCUMENT_PRESERVED,
                    paragraphs == paragraphs_before and at_end and saved["tables"][:-1] == original["tables"]
                    and all(saved[key] == original[key] for key in _KEPT_WITH_TABLE)
                    and without(saved, *_TABLE_PARTS) == without(original, *_TABLE_PARTS))


@register("snapshot_writer.table_appended")
def table_appended(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """An empty table with a header row was added at the end of the document.

    ``table_dimensions_and_contents``   one table more than before; the last one has ``table_rows`` rows and
                                        ``table_columns`` columns, its first row holds ``headers`` (equal as
                                        text) and every other cell is empty
    ``repeating_header``                its first row, and only that, repeats on every page
    ``table_at_end``                    the body is the initial body followed by the table; empty
                                        paragraphs around the table do not count
    ``document_preserved``              the non-empty paragraphs, the other tables, the page style, the
                                        bookmarks, the fields and everything else are as before

    Parameters: ``section``, ``document``, ``headers``, ``table_rows``, ``table_columns``. Raises when
    ``headers`` is not one non-blank text per column.
    """
    yield from document_checks(state, params, _table_audit)


def _page_audit(saved: Any, original: Any, data: Mapping[str, Any],
                params: Mapping[str, Any]) -> Iterator[Finding]:
    page, wanted, size = saved["page"], params["page"], params["pdf_page"]
    yield finding(params["page_check"],
                  page["IsLandscape"] is wanted["landscape"]
                  and abs(page["Width"] - wanted["width"]) <= wanted["tolerance"]
                  and abs(page["Height"] - wanted["height"]) <= wanted["tolerance"]
                  and all(abs(page[margin] - wanted["margin"]) <= wanted["tolerance"] for margin in _MARGINS))
    yield preserved(DOCUMENT_PRESERVED, without(saved, "page") == without(original, "page"))
    pages = data["files"].get(params["output"], {}).get("pdf", [])
    text = single_spaced(" ".join(p["text"] for p in pages))
    expected = single_spaced(" ".join(element.get("text", "") for element in original["body"]))
    yield finding(params["pdf_check"],
                  bool(pages) and text == expected
                  and all(abs(p["width"] - size["width"]) < size["tolerance"]
                          and abs(p["height"] - size["height"]) < size["tolerance"] for p in pages))


@register("snapshot_writer.page_exported")
def page_exported(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The page format was changed and the document exported as a PDF of that format.

    ``<page_check>``         the page style has the orientation, size and margins of ``page``
                             (``{"landscape", "width", "height", "margin", "tolerance"}``, 1/100 mm)
    ``document_preserved``   everything but the page style is as before
    ``<pdf_check>``          the file ``output`` is a PDF whose text is the initial body text (whitespace
                             aside) and whose pages all have the size of ``pdf_page``
                             (``{"width", "height", "tolerance"}``, points)

    Parameters: ``section``, ``document``, ``output``, ``page``, ``page_check``, ``pdf_page``, ``pdf_check``.
    """
    yield from document_checks(state, params, _page_audit)


def _strip_reference(snapshot: Any, displayed: str, prefix: str) -> None:
    """Remove ``displayed`` and the whitespace before it from the end of the last paragraph (in place)."""
    last = snapshot["paragraphs"][-1]
    for part in (snapshot["body"][-1], last):
        text = part.get("text", "")
        if displayed and text.endswith(displayed):
            text = text[:-len(displayed)]
        if single_spaced(text) == prefix:
            part["text"] = prefix
    runs, left = last["runs"], len(displayed)
    for run in reversed(runs):
        cut = min(left, len(run["text"]))
        run["text"] = run["text"][:-cut] if cut else run["text"]
        left -= cut
    while runs:
        runs[-1]["text"] = runs[-1]["text"].rstrip()
        if runs[-1]["text"]:
            break
        runs.pop()


def _reference_audit(saved: Any, original: Any, data: Mapping[str, Any],
                     params: Mapping[str, Any]) -> Iterator[Finding]:
    bookmark, anchor, prefix = params["bookmark"], params["anchor_text"], params["reference_prefix"]
    marks, fields = saved["bookmarks"], saved["fields"]
    new_fields = [f for f in fields if f not in original["fields"]]
    new_marks = [name for name in marks if name not in original["bookmarks"]]
    mark = (new_marks[0] if len(new_marks) == 1 and name_equal(bookmark, new_marks[0], rules=MACOS_RULES)
            else None)
    yield finding("bookmark_anchor",
                  mark is not None and without(marks, mark) == original["bookmarks"]
                  and (marks.get(mark) == anchor
                       or (marks.get(mark) == "" and saved.get("bookmark_paragraphs", {}).get(mark) == anchor)))
    references = [f for f in new_fields
                  if name_equal(bookmark, f.get("SourceName"), rules=MACOS_RULES) and f.get("SourceName") == mark
                  and f.get("ReferenceFieldSource") == _BOOKMARK_SOURCE and f.get("ReferenceFieldPart") in _PAGE_PARTS]
    yield finding("automatic_page_reference",
                  len(new_fields) == 1 and len(references) == 1
                  and single_spaced(references[0].get("prefix", "")) == prefix
                  and _PAGE_NUMBER.fullmatch(references[0].get("presentation", "")) is not None)
    after, before = copy.deepcopy(saved), copy.deepcopy(original)
    after["bookmarks"], after["fields"] = original["bookmarks"], original["fields"]
    if "bookmark_paragraphs" in after:
        after["bookmark_paragraphs"].pop(mark, None)
        if not after["bookmark_paragraphs"] and "bookmark_paragraphs" not in original:
            after.pop("bookmark_paragraphs")
    if references:
        # Only the whitespace next to the inserted field is incidental; every word, style and other
        # paragraph must be as before.
        displayed = references[0]["presentation"]
        _strip_reference(after, displayed, prefix)
        _strip_reference(before, "", prefix)
    yield preserved(DOCUMENT_PRESERVED, after == before)


@register("snapshot_writer.page_reference")
def page_reference(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """A bookmark was set and a cross-reference to its page inserted after a given text.

    ``bookmark_anchor``            exactly one bookmark is new, its name is ``bookmark`` (equal as a name) and
                                   it spans ``anchor_text`` or lies, without a span, in that paragraph
    ``automatic_page_reference``   exactly one field is new: a reference to that bookmark showing its page
                                   number, directly after the text ``reference_prefix``
    ``document_preserved``         without the bookmark and the field, the document is as before; whitespace
                                   between ``reference_prefix`` and the field does not count

    Parameters: ``section``, ``document``, ``bookmark``, ``anchor_text``, ``reference_prefix``.
    """
    yield from document_checks(state, params, _reference_audit)
