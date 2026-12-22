"""Slides and shapes of a collected presentation, and what it means that they were left alone.

A document holds ``slides``; a slide has a ``title``, ``bodies`` (the texts of its content placeholders),
``notes``, ``layout``, ``visible``, transition settings, ``animations`` and ``shapes``. A shape has a
``shape_type`` (the drawing service name), ``name``, ``text``, ``pos`` (``x``, ``y``) and ``size`` (``w``,
``h``) in 1/100 mm, ``rotate_angle`` and character, fill, line and graphic properties.

Two slides are the same when their *signatures* agree: every field above, with texts trimmed and each shape
reduced to its own signature. A shape's name counts without a trailing number, which the application assigns.
"""
from __future__ import annotations

import json
import re
from typing import Any, Collection, Mapping, Sequence

from ...matching.text_tiers import MACOS_RULES, text_equal

TITLE_SHAPE = "TitleTextShape"
OUTLINE_SHAPE = "OutlinerShape"
SUBTITLE_SHAPE = "SubtitleShape"
TEXT_SHAPE = "TextShape"
IMAGE_SHAPE = "GraphicObjectShape"
RECTANGLE_SHAPE = "RectangleShape"
CHARACTER_PROPERTIES = ("char_height_pt", "char_color", "char_font_name", "char_weight", "char_posture")
_APPEARANCE = CHARACTER_PROPERTIES + ("fill_color", "fill_style", "line_color", "line_width", "graphic_sha256",
                                      "graphic_crop")
_ASSIGNED_NUMBER = re.compile(r" \d+$")
_ANY_TITLE = "<title>"
MAX_REPORTED_SLIDES = 5


def has_kind(shape: Mapping[str, Any], kind: str) -> bool:
    """Whether the shape's type names ``kind``; a shape without a type is of no kind."""
    return kind in (shape.get("shape_type") or "")


def has_declared_kind(shape: Mapping[str, Any], kind: str) -> bool:
    """``has_kind`` for a shape that must declare its type: a null type is an error."""
    return kind in shape.get("shape_type", "")


def slide_titles(document: Mapping[str, Any]) -> list[str]:
    """The trimmed titles of the slides, in order."""
    return [(slide.get("title") or "").strip() for slide in (document.get("slides") or [])]


def slide_by_title(document: Mapping[str, Any], title: str) -> Mapping[str, Any] | None:
    """The first slide with exactly this title."""
    for slide in document.get("slides") or []:
        if (slide.get("title") or "").strip() == title:
            return slide
    return None


def titles_in_order(actual: Sequence[str], expected: Sequence[str], changed: int | None = None) -> bool:
    """Whether the titles are the expected ones; the one at position ``changed`` is compared in the text tier."""
    return len(actual) == len(expected) and all(
        text_equal(want, got, rules=MACOS_RULES) if i == changed else want == got
        for i, (want, got) in enumerate(zip(expected, actual)))


def shape_signature(shape: Mapping[str, Any], *, with_name: bool = True) -> tuple:
    """What identifies a shape: type, name, text, position, size, rotation and appearance."""
    position, size = shape.get("pos") or {}, shape.get("size") or {}
    return (
        str(shape.get("shape_type") or ""),
        _ASSIGNED_NUMBER.sub("", str(shape.get("name") or "")) if with_name else "",
        (shape.get("text") or "").strip(),
        int(position.get("x", 0)),
        int(position.get("y", 0)),
        int(size.get("w", 0)),
        int(size.get("h", 0)),
        int(shape.get("rotate_angle", 0) or 0),
        json.dumps({key: shape.get(key) for key in _APPEARANCE}, sort_keys=True),
    )


def shape_signatures(slide: Mapping[str, Any], *, without: Collection[str] = (), with_name: bool = True) -> list:
    """The signatures of the slide's shapes, leaving out the shapes of the kinds ``without``."""
    return [shape_signature(shape, with_name=with_name) for shape in (slide.get("shapes") or [])
            if not any(has_kind(shape, kind) for kind in without)]


def same_shapes_but_title_text(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """Whether two slides have the same shapes, names aside, when the text of a title does not count."""
    signatures: list[list] = []
    for slide in (before, after):
        found = []
        for shape in slide.get("shapes", []):
            item = dict(shape)
            if has_declared_kind(item, TITLE_SHAPE):
                item["text"] = _ANY_TITLE
            found.append(shape_signature(item, with_name=False))
        signatures.append(found)
    return signatures[0] == signatures[1]


def slide_signature(slide: Mapping[str, Any]) -> dict[str, Any]:
    """What identifies a slide: its texts, settings, the signatures of its shapes, the number of animations."""
    return {
        "title": (slide.get("title") or "").strip(),
        "bodies": [body.strip() for body in (slide.get("bodies") or [])],
        "notes": (slide.get("notes") or "").strip(),
        "layout": int(slide.get("layout") if slide.get("layout") is not None else -1),
        "visible": bool(slide.get("visible", True)),
        "change": int(slide.get("change") or 0),
        "transition_type": int(slide.get("transition_type") or 0),
        "transition_duration": round(float(slide.get("transition_duration") or 0.0), 3),
        "shapes": [shape_signature(shape) for shape in (slide.get("shapes") or [])],
        "animations_count": len(slide.get("animations") or []),
    }


def slides_preserved(before: Mapping[str, Any] | None, after: Mapping[str, Any], *,
                     titles: Sequence[str] | None = None, allowed_titles: Collection[str] = (),
                     allowed_fields: Mapping[str, Collection[str]] | None = None,
                     skipped_titles: Collection[str] = ()) -> tuple[bool, Any]:
    """Whether every slide of ``before`` is still in ``after``, found by its title, with the same signature.

    ``titles``: the exact titles ``after`` must have, in order. ``allowed_titles``: slides of ``before`` that
    may have changed or gone. ``allowed_fields``: per title, signature fields that may differ.
    ``skipped_titles``: slides of ``after`` that are not looked at. Without ``before`` only ``titles`` is
    checked. Returns the verdict and what differs (at most ``MAX_REPORTED_SLIDES`` changed slides).
    """
    if titles is not None:
        actual = slide_titles(after)
        if actual != titles:
            return False, {"reason": "slide_order_mismatch", "expected": titles, "actual": actual}
    if before is None:
        return True, "no_initial_document"
    allowed_fields = allowed_fields or {}
    initial = {(slide.get("title") or "").strip(): slide for slide in (before.get("slides") or [])}
    looked_at = [slide for slide in (after.get("slides") or [])
                 if (slide.get("title") or "").strip() not in skipped_titles]
    final = {(slide.get("title") or "").strip(): slide for slide in looked_at}
    differing: list[dict[str, str]] = []
    for title, slide in initial.items():
        if title in allowed_titles:
            continue
        current = final.get(title)
        if current is None:
            differing.append({"title": title, "reason": "slide_missing"})
            continue
        was, now = slide_signature(slide), slide_signature(current)
        for field in allowed_fields.get(title) or ():
            was.pop(field, None)
            now.pop(field, None)
        if was != now:
            differing.append({"title": title, "reason": "slide_changed"})
            if len(differing) >= MAX_REPORTED_SLIDES:
                break
    return not differing, differing
