"""Headers and footers of the page styles of a word processor document.

``page_styles`` maps a style name to its header and footer: ``header_is_on``, ``header_text`` and, where the
first or the left pages have their own (``first_is_shared`` / ``header_is_shared`` / ``footer_is_shared`` are
false), ``header_text_first`` / ``header_text_left``; ``footer_is_on``, ``footer_text``,
``footer_has_page_number_field`` with ``footer_page_number_offset`` and ``footer_page_number_type``, the same
with ``_first`` / ``_left``; ``page_style_numbering_type``; ``follow_style``, the style of the next page.
``page_styles_by_page`` maps a page number (as text) to the style that page uses.
"""
from __future__ import annotations

from typing import Any, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal

# The page style of a document that names none.
DEFAULT_PAGE_STYLE = "Standard"
MAX_STYLE_CHAIN = 5
# Numbering types of the office suite's interface: Arabic numerals, and "as the page style says".
ARABIC = 4
AS_PAGE_STYLE = 7


def first_page_style(document: Mapping[str, Any]) -> Any:
    """The name of the style of page one: as rendered, else the first paragraph's, else the default."""
    body = document.get("paragraphs") or []
    return ((document.get("page_styles_by_page") or {}).get("1")
            or (body[0].get("actual_page_style") if body else "") or DEFAULT_PAGE_STYLE)


def style_chain(styles: Mapping[str, Any], first: Any) -> list:
    """The styles the pages of a document take in turn, from ``first`` along ``follow_style``."""
    chain: list = []
    current = first
    while current and current not in chain and len(chain) < MAX_STYLE_CHAIN:
        chain.append(current)
        current = (styles.get(current) or {}).get("follow_style") or ""
    return chain


def header_reads(style: Mapping[str, Any], text: str) -> bool:
    """Whether every page of the style shows a header that reads ``text`` (text tier)."""
    if style.get("header_is_on") is not True:
        return False
    if not text_equal(text, style.get("header_text", "").strip(), rules=MACOS_RULES):
        return False
    if style.get("first_is_shared") is False and not text_equal(
            text, style.get("header_text_first", "").strip(), rules=MACOS_RULES):
        return False
    if style.get("header_is_shared") is False and not text_equal(
            text, style.get("header_text_left", "").strip(), rules=MACOS_RULES):
        return False
    return True


def footer_numbers_pages(style: Mapping[str, Any]) -> bool:
    """Whether every page of the style has a footer with a page number field that shows the page's own
    number in Arabic numerals."""
    if style.get("footer_is_on") is not True or style.get("footer_has_page_number_field") is not True:
        return False
    if style.get("footer_page_number_offset") not in (None, 0):
        return False
    if style.get("page_style_numbering_type") not in (None, ARABIC):
        return False
    if style.get("footer_page_number_type") not in (None, ARABIC, AS_PAGE_STYLE):
        return False
    if style.get("first_is_shared") is False and style.get("footer_has_page_number_field_first") is not True:
        return False
    if style.get("footer_is_shared") is False and style.get("footer_has_page_number_field_left") is not True:
        return False
    return True


def first_page_footer(style: Mapping[str, Any]) -> Any:
    """The footer text page one shows under ``style`` (empty when it has none)."""
    return (style.get("footer_text_first") if style.get("first_is_shared") is False
            else style.get("footer_text")) or ""
