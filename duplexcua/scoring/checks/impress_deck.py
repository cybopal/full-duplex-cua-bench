"""Checks about a presentation as a whole: is it open, how many slides, in which order, and were the slides
a task does not touch left alone.

Every function finds its document as ``impress_documents`` describes (``source_path``, or the ``copy_names``
parameters) and, unless stated otherwise, yields nothing when the document is not open.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from .impress_documents import FAIL_WHEN_CLOSED, SOURCE_PATH, find_document, located
from .impress_model import slide_by_title, slide_titles, slides_preserved, titles_in_order
from .registry import Check, check, register


@register("impress.document_open")
def document_open(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``doc_open``: the document ``source_path`` is open."""
    yield check("doc_open", find_document(state, params[SOURCE_PATH]) is not None, params[SOURCE_PATH])


@register("impress.slide_count")
def slide_count(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the document has ``count`` slides. With ``fail_when_closed`` a closed document fails it."""
    document, _ = located(state, params)
    if document is None:
        if params.get(FAIL_WHEN_CLOSED):
            yield check(params["name"], False)
        return
    slides = document.get("slides") or []
    yield check(params["name"], len(slides) == params["count"], len(slides))


@register("impress.slide_order")
def slide_order(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the slide titles are exactly ``titles``, in order.

    ``changed_position``: the title at that position is compared in the text tier (a title the user dictated).
    With ``fail_when_closed`` a closed document fails the check.
    """
    document, _ = located(state, params)
    if document is None:
        if params.get(FAIL_WHEN_CLOSED):
            yield check(params["name"], False)
        return
    actual = slide_titles(document)
    yield check(params["name"], titles_in_order(actual, params["titles"], params.get("changed_position")), actual)


@register("impress.slide_present")
def slide_present(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the document has a slide titled ``title``."""
    document, _ = located(state, params)
    if document is not None:
        yield check(params["name"], slide_by_title(document, params["title"]) is not None)


@register("impress.slides_preserved")
def preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the slides of the initial document are still there, unchanged (``impress_model``).

    Parameters, all optional but ``name``:

    ``titles``              the exact titles the document must have, in order
    ``allowed_titles``      initial slides that may have changed or gone
    ``allowed_fields``      ``{title: [signature field]}`` that may differ on that slide
    ``skip_position``       the slides titled like the one at this position are not compared (a new slide)
    ``ordered_as``          the check also needs these titles in order, the one at ``changed_position`` in the
                            text tier
    ``initial_required``    without an initial document the check fails for lack of evidence (otherwise
                            only the order can be judged, and the check holds)
    ``fail_when_closed``    a closed document fails the check instead of yielding nothing
    """
    document, before = located(state, params)
    if document is None and not params.get(FAIL_WHEN_CLOSED):
        return
    actual = slide_titles(document) if document is not None else []
    ok, detail = False, "document not open"
    if document is not None:
        position = params.get("skip_position")
        skipped = {actual[position]} if position is not None and len(actual) > position else set()
        ok, detail = slides_preserved(before, document, titles=params.get("titles"),
                                      allowed_titles=params.get("allowed_titles", ()),
                                      allowed_fields=params.get("allowed_fields"), skipped_titles=skipped)
    if "ordered_as" in params:
        ok = ok and titles_in_order(actual, params["ordered_as"], params.get("changed_position"))
    if params.get("initial_required") and before is None:
        yield {**check(params["name"], False, "missing initial document"), "evidence_missing": True}
    else:
        yield check(params["name"], ok, detail)
