"""Checks on a document a task creates next to the ones that were open.

The new documents are the open documents that are not the file ``guide_path``; the checks read the first of
them. Without a new document every check but ``<name>`` of ``writer.new_document`` fails.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal
from .registry import Check, check, register
from .writer_documents import is_document, open_documents
from .writer_page_styles import (first_page_footer, first_page_style, footer_numbers_pages, header_reads,
                                 style_chain)

NO_DOCUMENT = "no new document"
REPORTED_PARAGRAPHS = 5


def new_documents(state: Mapping[str, Any], params: Mapping[str, Any]) -> list:
    """The open documents other than the file ``guide_path``."""
    return [document for document in open_documents(state) if not is_document(document, params["guide_path"])]


@register("writer.new_document")
def new_document(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``<name>``: exactly one document is open besides the file ``guide_path``.

    Parameters: ``guide_path``, ``name``.
    """
    found = new_documents(state, params)
    yield check(params["name"], len(found) == 1, [document.get("url") for document in open_documents(state)])


@register("writer.new_document_title")
def new_document_title(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The body of the new document.

    ``<title_check>``    it has one paragraph only, which reads ``title`` (text tier) in the paragraph
                         style ``title_style``
    ``no_filler_pages``  it has ``page_count`` pages

    Parameters: ``guide_path``, ``title``, ``title_style``, ``title_check``, ``page_count``.
    """
    found = new_documents(state, params)
    if not found:
        yield check(params["title_check"], False, NO_DOCUMENT)
        yield check("no_filler_pages", False, NO_DOCUMENT)
        return
    document = found[0]
    body = document.get("paragraphs") or []
    holds = (len(body) == 1 and text_equal(params["title"], body[0].get("text"), rules=MACOS_RULES)
             and body[0].get("style") == params["title_style"])
    yield check(params["title_check"], holds,
                [{"text": paragraph.get("text"), "style": paragraph.get("style")}
                 for paragraph in body[:REPORTED_PARAGRAPHS]])
    yield check("no_filler_pages", (document.get("page_count") or 0) == params["page_count"],
                document.get("page_count"))


@register("writer.new_document_header_footer")
def new_document_header_footer(state: Mapping[str, Any], params: Mapping[str, Any],
                               reply: str) -> Iterator[Check]:
    """Header and footer of the new document, on the page style of page one and on every style that
    follows it.

    ``<header_check>``   each of those styles shows a header that reads ``header_text`` (text tier), on
                         first and left pages too where they have their own
    ``<footer_check>``   each of those styles has a footer with an Arabic page number field without an
                         offset, and the footer of page one shows ``first_page_footer_text``

    Parameters: ``guide_path``, ``header_text``, ``header_check``, ``first_page_footer_text``,
    ``footer_check``.
    """
    found = new_documents(state, params)
    if not found:
        yield check(params["header_check"], False, NO_DOCUMENT)
        yield check(params["footer_check"], False, NO_DOCUMENT)
        return
    document = found[0]
    styles: Any = document.get("page_styles") or {}
    first = first_page_style(document)
    chain = style_chain(styles, first)
    first_style = styles.get(first) or {}
    header = bool(chain) and all(header_reads(styles.get(name) or {}, params["header_text"]) for name in chain)
    shown = first_page_footer(first_style)
    footer = (bool(chain) and all(footer_numbers_pages(styles.get(name) or {}) for name in chain)
              and shown.strip() == params["first_page_footer_text"])
    detail = {"chain": chain, "p1_style": first_style}
    yield check(params["header_check"], header, detail)
    yield check(params["footer_check"], footer, detail)
