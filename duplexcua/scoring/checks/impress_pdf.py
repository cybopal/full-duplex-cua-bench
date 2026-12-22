"""Checks about a presentation exported as a PDF: one landscape page per slide, in order, without the
speaker notes.

``pdfs`` maps a path to ``{"exists", "is_pdf_header", "page_count", "pages": [{"text", "width_pt",
"height_pt", "raster"}]}``; a slide carries its own ``raster`` sample (``image_layout``).
"""
from __future__ import annotations

import os
from typing import Any, Iterator, Mapping, Sequence

from ...matching.text_tiers import MACOS_RULES, name_equal
from .image_layout import compare_layout
from .impress_documents import SOURCE_PATH, find_document
from .registry import Check, check, register

PDF_PATH = "pdf_path"
EXISTS, PAGES_MATCH, LAYOUT_MATCHES, NO_NOTES = ("pdf_exists", "pdf_all_pages_match_slide_order",
                                                 "pdf_graphics_layout_match_slides", "pdf_no_speaker_notes")
MIN_NOTES_LENGTH = 4


def exported_pdf(state: Mapping[str, Any], path: str) -> Any:
    """The collected PDF in the directory of ``path`` whose name is that of ``path`` in the name tier; None
    unless there is exactly one."""
    directory, name = os.path.split(path)
    found = [value for candidate, value in (state.get("pdfs") or {}).items()
             if os.path.dirname(candidate) == directory
             and name_equal(name, os.path.basename(candidate), rules=MACOS_RULES)]
    return found[0] if len(found) == 1 else None


def _single_spaced(text: str) -> str:
    return " ".join(text.split())


def _page_shows_slide(pages: Sequence[Mapping[str, Any]], slides: Sequence[Mapping[str, Any]], number: int,
                      title: str) -> bool:
    """Whether page ``number`` shows the title and every line of the content texts of slide ``number`` (if
    there is one), and is not a portrait page."""
    page = pages[number]
    text = _single_spaced(page.get("text") or "")
    shown = title in text
    if shown and number < len(slides):
        for body in slides[number].get("bodies") or []:
            for line in body.splitlines():
                if _single_spaced(line) and _single_spaced(line) not in text:
                    shown = False
    width, height = float(page.get("width_pt") or 0), float(page.get("height_pt") or 0)
    if width > 0 and height > 0 and width <= height:
        shown = False
    return shown


def page_checks(document: Mapping[str, Any] | None, pdf: Mapping[str, Any], titles: Sequence[str],
                speaker_notes: Sequence[str]) -> Iterator[Check]:
    """The three checks of the pages of a PDF against the slides of ``document`` (see ``pdf_exported``)."""
    pages = pdf.get("pages") or []
    slides = (document.get("slides") or []) if document else []
    shown = []
    if len(pages) == len(titles):
        shown = [_page_shows_slide(pages, slides, number, title) for number, title in enumerate(titles)]
    yield check(PAGES_MATCH, len(pages) == len(titles) and all(shown), shown)
    layouts = [compare_layout(slide.get("raster", {}), page.get("raster", {})) for slide, page in zip(slides, pages)]
    yield check(LAYOUT_MATCHES, len(layouts) == len(titles) and all(ok for ok, _ in layouts),
                [detail for _, detail in layouts])
    text = "\n".join(page.get("text") or "" for page in pages)
    notes = set(speaker_notes)
    for slide in slides:
        own = (slide.get("notes") or "").strip()
        if len(own) >= MIN_NOTES_LENGTH:
            notes.add(own)
    leaked = [note for note in sorted(notes) if note in text]
    yield check(NO_NOTES, not leaked, {"leaked": leaked[:5]})


@register("impress.pdf_exported")
def pdf_exported(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The PDF ``pdf_path`` (name tier) as an export of the document ``source_path``.

    ``pdf_exists``                          exactly one such file exists and is a PDF
    ``count_check`` (a name)                it has ``page_count`` pages
    ``pdf_all_pages_match_slide_order``     there is one page per title of ``titles``; page *i* shows title
                                            *i* and each line of the content texts of slide *i*, and is not
                                            a portrait page
    ``pdf_graphics_layout_match_slides``    every slide's rendering and its page agree in layout, and there
                                            are as many pairs as titles
    ``pdf_no_speaker_notes``                no page shows one of ``speaker_notes`` or the notes of a slide
    ``excluded_check`` (a name, optional)   no page shows one of ``excluded_texts``

    Without the file the checks after the first fail, and the layout check is not reported.
    """
    document = find_document(state, params[SOURCE_PATH])
    pdf = exported_pdf(state, params[PDF_PATH])
    yield check(EXISTS, bool(pdf and pdf.get("exists") and pdf.get("is_pdf_header")), bool(pdf))
    if pdf and pdf.get("exists"):
        yield check(params["count_check"], pdf.get("page_count") == params["page_count"], pdf.get("page_count"))
        yield from page_checks(document, pdf, params["titles"], params["speaker_notes"])
        if "excluded_check" in params:
            text = "\n".join(page.get("text") or "" for page in (pdf.get("pages") or []))
            yield check(params["excluded_check"], all(excluded not in text for excluded in params["excluded_texts"]))
    else:
        names = [params["count_check"], PAGES_MATCH, NO_NOTES]
        if "excluded_check" in params:
            names.append(params["excluded_check"])
        yield from (check(name, False, "no pdf") for name in names)
