"""Checks about the placeholders of one slide after its layout was changed: which column holds which text,
and whether title, content and the other shapes kept their place and style.

Lengths are 1/100 mm. A *slot* is where a layout puts a placeholder, as fractions of the slide's width and
height: ``[x, y, width, height]``. A placeholder is in a slot when each of the four is within
``SLOT_TOLERANCE`` of it (integer rounding by the application, not a move).
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping, Sequence

from .impress_documents import failed_when_absent, positioned
from .impress_model import (CHARACTER_PROPERTIES, OUTLINE_SHAPE, SUBTITLE_SHAPE, TITLE_SHAPE, has_declared_kind,
                            has_kind, shape_signatures, slide_by_title)
from .registry import Check, check, register

SLOT_TOLERANCE = 60
_RECTANGLE = ("x", "y", "w", "h")
_TITLE_STYLE = CHARACTER_PROPERTIES + ("rotate_angle",)


def content_placeholders(slide: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The content placeholders of a slide from left to right."""
    return sorted([shape for shape in (slide.get("shapes") or [])
                   if has_kind(shape, OUTLINE_SHAPE) or has_kind(shape, SUBTITLE_SHAPE)],
                  key=lambda shape: int((shape.get("pos") or {}).get("x", 0)))


def _slot(slide: Mapping[str, Any], fractions: Sequence[float], page: Sequence[int]) -> tuple:
    """A slot in 1/100 mm on this slide; ``page`` is the size of a slide that does not state its own."""
    width, height = slide.get("width_100mm", page[0]), slide.get("height_100mm", page[1])
    return (width * fractions[0], height * fractions[1], width * fractions[2], height * fractions[3])


def _within(rectangle: Sequence[Any], slot: Sequence[float]) -> bool:
    return all(abs(a - b) <= SLOT_TOLERANCE for a, b in zip(rectangle, slot))


def _rectangle(shape: Mapping[str, Any]) -> tuple:
    return tuple((shape.get("pos", {}) | shape.get("size", {})).get(key, 0) for key in _RECTANGLE)


@register("impress.slide_columns")
def slide_columns(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The texts of the content placeholders of the slide at ``position``, from left to right.

    ``count_check``: the slide has at least as many content placeholders as ``columns`` has entries. Then one
    check per entry ``{"name", "text"}``: the placeholder's text, white space collapsed, is ``text``. A slide
    with fewer placeholder shapes is read through its content texts in their stored order.
    """
    document, _, slide = positioned(state, params)
    if slide is None:
        yield from failed_when_absent(params, document, [params["count_check"]]
                                      + [column["name"] for column in params["columns"]])
        return
    columns = params["columns"]
    placeholders = content_placeholders(slide)
    if len(placeholders) >= len(columns):
        texts = [(placeholder.get("text") or "").strip() for placeholder in placeholders[:len(columns)]]
    else:
        bodies = slide.get("bodies") or []
        texts = [(bodies[i] if len(bodies) > i else "").strip() for i in range(len(columns))]
    yield check(params["count_check"],
                len(placeholders) >= len(columns) or len(slide.get("bodies") or []) >= len(columns),
                len(placeholders))
    for column, text in zip(columns, texts):
        yield check(column["name"], " ".join(text.split()) == column["text"], text)


def _title_kept(slide: Mapping[str, Any], original: Mapping[str, Any] | None, params: Mapping[str, Any]) -> bool:
    titles = [shape for shape in slide.get("shapes", []) if has_declared_kind(shape, TITLE_SHAPE)]
    earlier = [shape for shape in (original or {}).get("shapes", []) if has_declared_kind(shape, TITLE_SHAPE)]
    if not len(earlier) == len(titles) == 1:
        return False
    was, now = earlier[0], titles[0]
    same_style = all(was.get(key) == now.get(key) for key in _TITLE_STYLE)
    slot = _slot(slide, params["title_slot"], params["title_page"])
    return same_style and (_rectangle(was) == _rectangle(now) or _within(_rectangle(now), slot))


def _content_kept(slide: Mapping[str, Any], original: Mapping[str, Any] | None,
                  params: Mapping[str, Any]) -> tuple[bool, dict]:
    earlier = [shape for shape in (original or {}).get("shapes", []) if has_declared_kind(shape, OUTLINE_SHAPE)]
    placeholders = content_placeholders(slide)
    first = placeholders[0] if placeholders else {}
    position, size = first.get("pos", {}), first.get("size", {})
    same_style = bool(earlier) and all(first.get(key) == earlier[0].get(key) for key in CHARACTER_PROPERTIES)
    slot = _slot(slide, params["content_slot"], params["content_page"])
    rectangle = (position.get("x", -1), position.get("y", -1), size.get("w", 0), size.get("h", 0))
    return same_style and _within(rectangle, slot), {"pos": position, "size": size}


@register("impress.placeholders_kept")
def placeholders_kept(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """Up to three checks about the slide at ``position`` against the initial slide titled ``initial_title``.

    ``title_check``     both have one title shape, with the same character style and rotation, and it is
                        where it was or in ``title_slot``
    ``content_check``   the leftmost content placeholder has the character style of the initial slide's
                        first one and is in ``content_slot``
    ``others_check``    the shapes that are neither title nor outline are the same; only emitted when the
                        initial slide exists

    ``title_page`` and ``content_page`` are the ``[width, height]`` assumed for a slide without a size.
    """
    _, before, slide = positioned(state, params)
    if slide is None:
        return
    original = slide_by_title(before, params["initial_title"]) if before is not None else None
    yield check(params["title_check"], _title_kept(slide, original, params))
    yield check(params["content_check"], *_content_kept(slide, original, params))
    if original is not None:
        kinds = (TITLE_SHAPE, OUTLINE_SHAPE)
        yield check(params["others_check"],
                    shape_signatures(original, without=kinds) == shape_signatures(slide, without=kinds))
