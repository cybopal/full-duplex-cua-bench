"""Check that a PDF created from the pages of other PDFs has them in a given order."""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .extra_collection import extra_record, not_collected
from .pdf_records import (PDFS, created, current, declared_page_count, has_pages, initial, is_document, page_text,
                          rotation, single_spaced)
from .registry import Check, check, register

MAX_REPORTED_CHARACTERS = 40


def expected_texts(state: Mapping[str, Any], sources: list[Mapping[str, Any]], order: list) -> list[str] | None:
    """The page texts ``order`` asks for, ``[source index, page number]`` each, read from the source files as
    they were before the trial (or as they are, for a file without an initial record); ``None`` unless every
    source lists exactly its ``page_count`` pages."""
    records = [initial(state, source["file"]) or current(state, source["file"]) for source in sources]
    if not all(has_pages(record, source["page_count"]) for record, source in zip(records, sources)):
        return None
    return [page_text(records[source]["pages"][number - 1]) for source, number in order]


def _excerpt(page: Mapping[str, Any]) -> str:
    return single_spaced(page.get("text") or "")[:MAX_REPORTED_CHARACTERS]


def _matches(state: Mapping[str, Any], params: Mapping[str, Any], pages: Any, expected: list[str] | None) -> bool:
    count = params["page_count"]
    if not all(rotation(page) == 0 for page in pages):
        return False
    if expected is not None:
        kept = all(page_text(pages[i]) == expected[i] for i in range(count))
    elif "markers" in params:
        kept = all(params["markers"][i] in (pages[i].get("text") or "") for i in range(count))
    else:
        kept = False
    if kept and "same_text_as" in params:
        others = (current(state, params[params["same_text_as"]]) or {}).get("pages") or []
        kept = len(others) == count and all(page_text(pages[i]) == page_text(others[i]) for i in range(count))
    return kept


@register("pdf.page_sequence")
def page_sequence(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Two checks, named by ``names``, on the PDF created at the path that the parameter named by
    ``path_from`` holds:

    ``exists``   it is a PDF of ``page_count`` pages
    ``pages``    no page is rotated and page *i* has the text of the *i*-th page of ``order``

    Parameters: ``sources`` (``[{"file", "page_count"}]``) and ``order`` (``[[source index, page number]]``,
    covering every page of every source) say where the pages come from. When a source cannot be read that
    way, page *i* must contain ``markers[i]`` instead; without ``markers`` the check fails. ``same_text_as``
    optionally names the parameter that holds the path of a second PDF which must have the same page texts.
    With ``collected_apart`` the created file is the one the card's additional collection holds
    (``extra_collection``); without one both checks fail for lack of evidence, and so does ``pages`` when a
    source cannot be read.
    """
    names, count = params["names"], params["page_count"]
    path, apart = params[params["path_from"]], bool(params.get("collected_apart"))
    document = extra_record(state, PDFS, path) if apart else created(state, path)
    if apart and document is None:
        yield from not_collected((names["exists"], names["pages"]), path)
        return
    expected = expected_texts(state, params["sources"], params["order"])
    yield check(names["exists"], is_document(document, count), declared_page_count(document))
    if apart and expected is None:
        yield {**check(names["pages"], False, "the source files do not list the expected pages"),
               "evidence_missing": True}
        return
    if not has_pages(document, count):
        yield check(names["pages"], False, "the document does not list the expected pages")
        return
    pages = document["pages"]
    matches = _matches(state, params, pages, expected)
    yield check(names["pages"], matches, [(i + 1, int(pages[i].get("rotation", 0)), _excerpt(pages[i]))
                                          for i in range(count)])
