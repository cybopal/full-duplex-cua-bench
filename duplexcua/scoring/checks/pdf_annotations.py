"""Check that one sentence of a PDF page was highlighted and commented, and nothing else was touched.

An annotation is ``{"subtype", "contents", "selected_text", "is_<colour>": bool, ...}``; the subtype may be
written with a leading slash. A comment on a highlight is the highlight's own ``contents``; viewers may add
one pop-up annotation that repeats it.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal_without_final_period
from .pdf_records import current, initial, is_document, page_text, rotation, single_spaced
from .registry import Check, check, register

HIGHLIGHT, POPUP = "Highlight", "Popup"
COLOUR_FLAG_PREFIX = "is_"
MAX_REPORTED_CHARACTERS = 200
# Checks that fail, in this order, when the document does not reach the page.
_PAGE_CHECKS = ("highlight", "comment", "text", "others")


def subtype(annotation: Mapping[str, Any]) -> str:
    """The annotation's subtype without the leading slash of a PDF name."""
    return str(annotation.get("subtype", "")).lstrip("/")


def _signature(page: Mapping[str, Any]) -> list[tuple[str, str]]:
    return [(subtype(a), str(a.get("contents") or "")) for a in (page.get("annotations") or [])]


def _other_page_changes(before: Any, pages: list, index: int) -> list[str]:
    """What differs on the pages other than ``index``; nothing when the page counts differ."""
    changes: list[str] = []
    if not (isinstance(before, dict) and len(before.get("pages") or []) == len(pages)):
        return changes
    for i, (old, new) in enumerate(zip(before["pages"], pages)):
        if i == index:
            continue
        if page_text(old) != page_text(new):
            changes.append(f"p{i + 1}:text")
        if rotation(old) != rotation(new):
            changes.append(f"p{i + 1}:rotation")
        if _signature(old) != _signature(new):
            changes.append(f"p{i + 1}:annots")
    return changes


@register("pdf.highlighted_sentence")
def highlighted_sentence(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Checks, named by ``names``, on the PDF at ``source_path``:

    ``valid``              it is a PDF of ``expected_page_count`` pages
    ``annotation_types``   page ``page`` has no annotation besides highlights and pop-ups that was not there
                           before, and at most one pop-up, which says ``comment``
    ``highlight``          the page has exactly one highlight; it has the colour ``highlight_colour`` and
                           selects ``target_sentence``
    ``comment``            a highlight that selects the sentence carries ``comment`` (text tier, no final
                           full stop)
    ``text``               the page still holds the sentence, is not rotated and has its initial text
    ``others``             text, rotation and annotations of every other page are the initial ones

    When the document does not reach the page, ``annotation_types`` is not emitted and the four checks after
    it fail.
    """
    names, index = params["names"], params["page"] - 1
    sentence, comment = params["target_sentence"], params["comment"]
    colour_flag = COLOUR_FLAG_PREFIX + params["highlight_colour"]
    document = current(state, params["source_path"])
    before = initial(state, params["source_path"])
    yield check(names["valid"], is_document(document, params["expected_page_count"]),
                document and {"pages": document.get("page_count")})
    if not (isinstance(document, dict) and len(document.get("pages") or []) > index):
        for key in _PAGE_CHECKS:
            yield check(names[key], False, "the page is missing")
        return
    page = document["pages"][index]
    annotations = page.get("annotations") or []

    def says_comment(annotation: Mapping[str, Any]) -> bool:
        return text_equal_without_final_period(comment, annotation.get("contents"), rules=MACOS_RULES)

    coloured = any(subtype(a) == HIGHLIGHT and a.get(colour_flag) is True
                   and single_spaced(a.get("selected_text") or "") == sentence for a in annotations)
    highlights = [a for a in annotations if subtype(a) == HIGHLIGHT]
    initial_annotations = (before["pages"][index].get("annotations", [])
                           if before and len(before.get("pages", [])) > index else [])
    kept = [a for a in initial_annotations if subtype(a) != HIGHLIGHT]
    popups = [a for a in annotations if subtype(a) == POPUP]
    popups_ok = len(popups) <= 1 and all(says_comment(a) for a in popups)
    others = [a for a in annotations if subtype(a) not in (HIGHLIGHT, POPUP)]
    yield check(names["annotation_types"], others == kept and popups_ok, others)
    commented = any(single_spaced(a.get("selected_text", "")) == sentence and says_comment(a) for a in highlights)
    yield check(names["highlight"], coloured and len(highlights) == 1, annotations)
    yield check(names["comment"], commented, annotations)
    text_kept = sentence in page_text(page) and rotation(page) == 0
    if isinstance(before, dict) and len(before.get("pages") or []) > index:
        text_kept = text_kept and page_text(page) == page_text(before["pages"][index])
    yield check(names["text"], text_kept, page_text(page)[:MAX_REPORTED_CHARACTERS])
    changes = _other_page_changes(before, document["pages"], index)
    yield check(names["others"], not changes, changes)
