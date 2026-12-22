"""Checks on the pages of a PDF that a trial rotated, and on a run of its pages saved as a new PDF."""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .extra_collection import extra_record, not_collected
from .pdf_records import (PDFS, created, current, declared_page_count, has_pages, initial, is_document, original,
                          page_text, rotation)
from .registry import Check, check, register


def _annotations(page: Mapping[str, Any]) -> list[tuple]:
    return [(a.get("subtype"), a.get("contents"), a.get("color_rgb")) for a in page.get("annotations", [])]


def _content_kept(document: Mapping[str, Any], before: Any, page_count: int) -> bool:
    """Whether every page has its initial text and every page the initial record also lists has its initial
    annotations. The texts are only compared when the initial record lists ``page_count`` pages."""
    kept = True
    if has_pages(before, page_count):
        kept = all(page_text(document["pages"][i]) == page_text(before["pages"][i]) for i in range(page_count))
    return kept and all(_annotations(page) == _annotations(old)
                        for page, old in zip(document["pages"], (before or {}).get("pages", [])))


@register("pdf.page_rotations")
def page_rotations(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Two checks, named by ``names``, on the PDF at ``source_path``:

    ``page_count``   it declares ``expected_source_pages`` pages
    ``rotations``    its pages are rotated by ``rotations`` (degrees, one per page) and their text and
                     annotations are the initial ones; fails when it does not list that many pages
    """
    names, page_count = params["names"], int(params["expected_source_pages"])
    document = current(state, params["source_path"])
    before = initial(state, params["source_path"])
    yield check(names["page_count"], isinstance(document, dict) and document.get("page_count") == page_count,
                declared_page_count(document))
    if not has_pages(document, page_count):
        yield check(names["rotations"], False, "the document does not list the expected pages")
        return
    rotations = [rotation(page) for page in document["pages"]]
    kept = _content_kept(document, before, page_count)
    yield check(names["rotations"], rotations == list(params["rotations"]) and kept,
                {"rotations": rotations, "content_kept": kept})


@register("pdf.extracted_pages")
def extracted_pages(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Three checks, named by ``names``, on the PDF created at ``excerpt_path`` from the one at
    ``source_path``:

    ``exists``      it is a PDF with as many pages as ``rotations`` has entries
    ``rotations``   its pages are rotated by ``rotations`` (degrees, one per page)
    ``content``     its pages have the text of the source's pages from ``first_page`` on

    The source's text is its initial one when the initial record reaches the last of those pages, else its
    current one. The last two checks fail when either file does not list the pages. With ``collected_apart``
    the created file is the one the card's additional collection holds (``extra_collection``); without one the
    three checks fail for lack of evidence.
    """
    names, expected = params["names"], list(params["rotations"])
    first, count = params["first_page"] - 1, len(expected)
    document = current(state, params["source_path"])
    before = initial(state, params["source_path"])
    if params.get("collected_apart"):
        excerpt = extra_record(state, PDFS, params["excerpt_path"])
        if excerpt is None:
            yield from not_collected((names["exists"], names["rotations"], names["content"]), params["excerpt_path"])
            return
    else:
        excerpt = created(state, params["excerpt_path"])
    yield check(names["exists"], is_document(excerpt, count), declared_page_count(excerpt))
    source = original(before, document, first + count)
    if not (has_pages(excerpt, count) and isinstance(source, dict)
            and len(source.get("pages") or []) >= first + count):
        yield check(names["rotations"], False, "the pages are missing")
        yield check(names["content"], False, "the pages are missing")
        return
    rotations = [rotation(page) for page in excerpt["pages"]]
    yield check(names["rotations"], rotations == expected, rotations)
    yield check(names["content"], all(page_text(excerpt["pages"][i]) == page_text(source["pages"][first + i])
                                      for i in range(count)))
