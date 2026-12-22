"""Headings and the table of contents of a word processor document.

A document lists its generated indexes under ``indexes``: ``[{"title", "level", "text", "para_before"}]``,
``text`` being the rendered index line by line (title first) and ``para_before`` the text of the paragraph
it follows. A paragraph carries the ``page_number`` it was rendered on.
"""
from __future__ import annotations

import re
from typing import Any, Iterator, Mapping

from .registry import Check, check, register
from .writer_documents import document_name, initial_document_at, task_document
from .writer_paragraphs import find_paragraph

# Names of the built-in heading style of a level, as shown and as stored.
HEADING_STYLES = ("Heading {level}", "Heading_20_{level}")
_FINAL_NUMBER = re.compile(r"(\d+)\s*$")


def is_heading(paragraph: Any, level: int) -> bool:
    """Whether a paragraph is a heading of ``level``: by its outline level or by its style."""
    if not isinstance(paragraph, dict):
        return False
    return (int(paragraph.get("outline_level") or 0) == level
            or str(paragraph.get("style", "")) in tuple(name.format(level=level) for name in HEADING_STYLES))


def contents_listed(document: Mapping[str, Any], contents: Mapping[str, Any], headings: list[str],
                    default_title: str, before: Mapping[str, Any] | None) -> tuple[bool, dict[str, Any]]:
    """Whether a table of contents lists exactly ``headings``, each with the page it is on, and still
    stands where the first index of ``before`` stood.

    A heading is listed by a line that contains it and ends with a number; the number must be the heading
    paragraph's page when that is known. A line that lists no heading is one too many.
    """
    title = (contents.get("title") or default_title).strip()
    lines = [line.strip() for line in contents.get("text", "").splitlines() if line.strip()]
    entries = [line for line in lines if line != title]
    listed: set[str] = set()
    details = []
    holds = True
    for heading in headings:
        paragraph = find_paragraph(document, heading)
        page = paragraph.get("page_number") if paragraph else None
        matched, found = False, None
        for line in entries:
            if heading not in line:
                continue
            found = line
            number = _FINAL_NUMBER.search(line)
            if number and (page is None or int(number.group(1)) == int(page)):
                matched = True
                listed.add(line)
                break
        holds = holds and matched
        details.append({"heading": heading, "actual_page": page, "toc_line": found, "matched": matched})
    extra = [line for line in entries if line not in listed]
    position, stood_after = True, None
    if isinstance(before, dict) and (before.get("indexes") or []):
        stood_after = before["indexes"][0].get("para_before")
        position = stood_after is None or contents.get("para_before") == stood_after
    return holds and not extra and position, {
        "entries": details, "extra_entries": extra, "position_ok": position,
        "init_para_before": stood_after, "final_para_before": contents.get("para_before")}


@register("writer.paragraph_is_heading")
def paragraph_is_heading(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``<name>``: the paragraph that reads exactly ``paragraph`` is a heading of ``level``.

    Parameters: the document, ``paragraph``, ``level``, ``name``.
    """
    document = task_document(state, params)
    if document is None:
        return
    found = find_paragraph(document, params["paragraph"])
    yield check(params["name"], is_heading(found, params["level"]),
                found and {"style": found.get("style"), "outline": found.get("outline_level")})


@register("writer.table_of_contents")
def table_of_contents(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The document's one table of contents.

    ``single_native_toc``                      the document has exactly one generated index
    ``toc_title_and_level``                    its first index is titled ``toc_title`` and covers
                                               ``toc_levels`` outline levels
    ``toc_contains_all_headings_with_pages``   that index lists exactly ``headings`` with their pages and
                                               has not moved (``contents_listed``)

    The last two fail when there is no index. Parameters: the document, ``toc_title`` (also the title an
    untitled index is taken to have), ``toc_levels``, ``headings``.
    """
    document = task_document(state, params)
    if document is None:
        return
    indexes = document.get("indexes") or []
    yield check("single_native_toc", len(indexes) == 1, len(indexes))
    if not indexes:
        yield check("toc_title_and_level", False, "no toc")
        yield check("toc_contains_all_headings_with_pages", False, "no toc")
        return
    contents = indexes[0]
    yield check("toc_title_and_level",
                contents.get("title") == params["toc_title"]
                and int(contents.get("level") or 0) == params["toc_levels"],
                {"title": contents.get("title"), "level": contents.get("level")})
    holds, detail = contents_listed(document, contents, params["headings"], params["toc_title"],
                                    initial_document_at(state, document_name(params)))
    yield check("toc_contains_all_headings_with_pages", holds, detail)
