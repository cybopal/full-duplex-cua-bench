"""Checks about one slide of a presentation, named by its position: title, notes, layout, and what must
survive when a slide is retitled or duplicated.

Every function finds its document and slide as ``impress_documents`` describes. Unless ``fail_when_closed`` /
``fail_without_slide`` say otherwise, a function yields nothing when the document is not open or has no slide
at the position.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal
from .impress_documents import failed_when_absent, located, positioned
from .impress_model import TITLE_SHAPE, same_shapes_but_title_text, shape_signatures
from .registry import Check, check, register


def _trimmed(slide: Mapping[str, Any], field: str) -> str:
    return (slide.get(field) or "").strip()


def _bodies(slide: Mapping[str, Any]) -> list[str]:
    return [body.strip() for body in (slide.get("bodies") or [])]


@register("impress.slide_title")
def slide_title(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the slide at ``position`` is titled ``title`` (text tier)."""
    document, _, slide = positioned(state, params)
    if slide is None:
        yield from failed_when_absent(params, document, [params["name"]])
        return
    yield check(params["name"], text_equal(params["title"], _trimmed(slide, "title"), rules=MACOS_RULES),
                slide.get("title"))


@register("impress.slide_notes")
def slide_notes(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the speaker notes of the slide at ``position`` are exactly ``notes``."""
    document, _, slide = positioned(state, params)
    if slide is None:
        yield from failed_when_absent(params, document, [params["name"]])
        return
    yield check(params["name"], _trimmed(slide, "notes") == params["notes"], slide.get("notes"))


@register("impress.slide_layout")
def slide_layout(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the slide at ``position`` uses the layout number ``layout``."""
    document, _, slide = positioned(state, params)
    if slide is None:
        yield from failed_when_absent(params, document, [params["name"]])
        return
    yield check(params["name"], slide.get("layout") == params["layout"], slide.get("layout"))


@register("impress.retitled_slide_preserved")
def retitled_slide_preserved(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """``name``: the slide at ``position`` kept everything but its title.

    It is visible and its content texts still contain ``body_text``; when the initial document has a slide at
    the position, the notes and every shape (the title's text aside) are the same as there.
    """
    document, before, slide = positioned(state, params)
    if slide is None:
        yield from failed_when_absent(params, document, [params["name"]])
        return
    kept = bool(slide.get("visible", True)) and params["body_text"] in " ".join(slide.get("bodies") or [])
    earlier = (before.get("slides") or []) if before is not None else []
    original = earlier[params["position"]] if len(earlier) > params["position"] else None
    if original is not None:
        if _trimmed(slide, "notes") != _trimmed(original, "notes"):
            kept = False
        was = shape_signatures(original, without=(TITLE_SHAPE,))
        now = shape_signatures(slide, without=(TITLE_SHAPE,))
        if was != now or not same_shapes_but_title_text(original, slide):
            kept = False
    yield check(params["name"], kept)


@register("impress.duplicated_slide")
def duplicated_slide(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Four checks about the slide at ``position`` as a duplicate of the slide before it.

    ``source_check``    the slide before it has exactly the content texts ``bodies``
    ``copy_check``      the duplicate is visible, with the same content texts and layout
    ``notes_check``     the duplicate's speaker notes are exactly ``notes``
    ``shapes_check``    the duplicate has the same shapes (names and the title's text aside), at least one of
                        them not a title

    All four fail when the document has no slide at the position.
    """
    document, _ = located(state, params)
    if document is None:
        return
    names = [params[key] for key in ("source_check", "copy_check", "notes_check", "shapes_check")]
    slides = document.get("slides") or []
    if len(slides) <= params["position"]:
        yield from (check(name, False, "too few slides") for name in names)
        return
    source, duplicate = slides[params["position"] - 1], slides[params["position"]]
    yield check(names[0], _bodies(source) == params["bodies"], source.get("bodies"))
    yield check(names[1], bool(duplicate.get("visible", True)) and _bodies(duplicate) == _bodies(source)
                and duplicate.get("layout") == source.get("layout"))
    yield check(names[2], _trimmed(duplicate, "notes") == params["notes"], duplicate.get("notes"))
    was = shape_signatures(source, without=(TITLE_SHAPE,), with_name=False)
    now = shape_signatures(duplicate, without=(TITLE_SHAPE,), with_name=False)
    yield check(names[3], was == now and len(now) >= 1 and same_shapes_but_title_text(source, duplicate))
