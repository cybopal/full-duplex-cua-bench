"""Checks about a picture placed on a slide: which picture, its description, size, position and what it covers.

Lengths are 1/100 mm; a point is 1/72 inch. The picture is the slide's one graphic shape, with
``graphic_size_px`` (the pixel size of its source), ``graphic_sha256``, ``graphic_crop``, ``title`` and
``description``.
"""
from __future__ import annotations

from typing import Any, Iterator, Mapping

from ...matching.text_tiers import MACOS_RULES, text_equal_without_final_period
from .impress_documents import located
from .impress_model import (IMAGE_SHAPE, OUTLINE_SHAPE, RECTANGLE_SHAPE, SUBTITLE_SHAPE, TEXT_SHAPE,
                            has_declared_kind, has_kind, shape_signatures, slide_by_title)
from .registry import Check, check, register

HUNDREDTH_MM_PER_INCH, POINTS_PER_INCH = 2540.0, 72.0
SIZE_TOLERANCE = 250            # of the width and of the horizontal centre
RATIO_TOLERANCE = 0.03
PAGE_MARGIN_TOLERANCE = 50
DEFAULT_CHARACTER_HEIGHT_PT = 24.0
CHARACTERS_PER_LINE = 46
LINE_SPACING = 1.45
TEXT_PADDING = 450
_CROP_SIDES = ("top", "bottom", "left", "right")
SINGLE, IDENTITY, DESCRIPTION, RATIO = ("has_single_image", "image_identity_and_uncropped", "image_alt_text",
                                        "aspect_ratio_preserved")
UPRIGHT, CENTRED, INSIDE, CLEAR = "no_rotation", "horizontally_centered", "within_page_bounds", "no_text_overlap"


def text_height(shape: Mapping[str, Any]) -> int:
    """An estimate of how far down the text of a placeholder reaches, at most the placeholder's height."""
    text = (shape.get("text") or "").strip()
    height = int((shape.get("size") or {}).get("h", 0))
    if not text:
        return 0
    character = float(shape.get("char_height_pt") or DEFAULT_CHARACTER_HEIGHT_PT)
    lines = sum(max(1, (len(line) + CHARACTERS_PER_LINE - 1) // CHARACTERS_PER_LINE) for line in text.splitlines())
    estimate = int(lines * character * HUNDREDTH_MM_PER_INCH / POINTS_PER_INCH * LINE_SPACING) + TEXT_PADDING
    return min(height, estimate)


def _covers_something(slide: Mapping[str, Any], x: Any, y: Any, w: Any, h: Any) -> bool:
    """Whether the rectangle overlaps the text of a text shape or a rectangle shape of the slide."""
    covered = False
    for shape in slide.get("shapes") or []:
        if has_kind(shape, TEXT_SHAPE) or has_kind(shape, OUTLINE_SHAPE) or has_kind(shape, SUBTITLE_SHAPE):
            if not (shape.get("text") or "").strip():
                continue
            left, top = (shape.get("pos") or {}).get("x", 0), (shape.get("pos") or {}).get("y", 0)
            width = (shape.get("size") or {}).get("w", 0)
            height = text_height(shape)
            if x < left + width and x + w > left and y < top + height and y + h > top:
                covered = True
    for shape in slide.get("shapes", []):
        if has_declared_kind(shape, IMAGE_SHAPE) or not has_declared_kind(shape, RECTANGLE_SHAPE):
            continue
        left, top = shape.get("pos", {}).get("x", 0), shape.get("pos", {}).get("y", 0)
        width, height = shape.get("size", {}).get("w", 0), shape.get("size", {}).get("h", 0)
        covered = covered or (x < left + width and x + w > left and y < top + height and y + h > top)
    return covered


def picture_checks(slide: Mapping[str, Any], params: Mapping[str, Any], page: tuple[int, int]) -> Iterator[Check]:
    """The nine checks of ``impress.slide_picture`` for a slide of the size ``page``."""
    pictures = [shape for shape in (slide.get("shapes") or []) if has_kind(shape, IMAGE_SHAPE)]
    yield check(SINGLE, len(pictures) == 1, len(pictures))
    if not pictures:
        for name in (IDENTITY, DESCRIPTION, params["width_check"], RATIO, UPRIGHT, CENTRED, INSIDE, CLEAR):
            yield check(name, False, "no image")
        return
    picture = pictures[0]
    pixels = picture.get("graphic_size_px") or {}
    has_pixels = bool(pixels.get("w") and pixels.get("h") and int(pixels["w"]) > 0 and int(pixels["h"]) > 0)
    crop = picture.get("graphic_crop") or {}
    uncropped = all(int(crop.get(side, 0) or 0) == 0 for side in _CROP_SIDES)
    expected_pixels = tuple(params["expected_px"]) if params.get("expected_px") else None
    right_pixels = True
    if expected_pixels and has_pixels:
        right_pixels = int(pixels["w"]) == expected_pixels[0] and int(pixels["h"]) == expected_pixels[1]
    right_source = True
    if params.get("expected_graphic_sha256"):
        right_source = picture.get("graphic_sha256") == params["expected_graphic_sha256"]
    yield check(IDENTITY, has_pixels and uncropped and right_pixels and right_source,
                {"px": pixels, "crop": crop, "sha": picture.get("graphic_sha256")})
    described = (picture.get("title") or "").strip() or (picture.get("description") or "").strip()
    yield check(DESCRIPTION, text_equal_without_final_period(params["alt_text"], described, rules=MACOS_RULES))
    expected_width = params["width_pt"] * HUNDREDTH_MM_PER_INCH / POINTS_PER_INCH
    w, h = (picture.get("size") or {}).get("w", 0), (picture.get("size") or {}).get("h", 0)
    x, y = (picture.get("pos") or {}).get("x", 0), (picture.get("pos") or {}).get("y", 0)
    yield check(params["width_check"], abs(w - expected_width) <= SIZE_TOLERANCE, w)
    if has_pixels:
        source_ratio = pixels["w"] / pixels["h"]
        ratio = w / h if h else 0
        yield check(RATIO, abs(ratio - source_ratio) <= RATIO_TOLERANCE)
    else:
        yield check(RATIO, False, "missing pixel dimensions")
    rotation = picture.get("rotate_angle", 0) or 0
    yield check(UPRIGHT, rotation == 0, rotation)
    yield check(CENTRED, abs(x + w / 2.0 - page[0] / 2.0) <= SIZE_TOLERANCE)
    yield check(INSIDE, x >= 0 and y >= 0 and (x + w) <= page[0] + PAGE_MARGIN_TOLERANCE
                and (y + h) <= page[1] + PAGE_MARGIN_TOLERANCE, {"x": x, "y": y, "w": w, "h": h})
    yield check(CLEAR, not _covers_something(slide, x, y, w, h))


@register("impress.slide_picture")
def slide_picture(state: Mapping[str, Any], params: Mapping[str, Any], reply: str) -> Iterator[Check]:
    """The picture on the slide titled ``title``; nothing when the document or the slide is missing.

    ``has_single_image``                the slide has exactly one picture; without any, the others fail
    ``image_identity_and_uncropped``    it knows its pixel size, is not cropped, and has the pixel size
                                        ``expected_px`` and digest ``expected_graphic_sha256`` where given
    ``image_alt_text``                  its title (or else its description) is ``alt_text`` in the text
                                        tier, without a final full stop
    ``width_check`` (a name)            it is ``width_pt`` points wide
    ``aspect_ratio_preserved``, ``no_rotation``, ``horizontally_centered``, ``within_page_bounds``
    ``no_text_overlap``                 it covers neither the text of a text shape nor a rectangle
    ``shapes_check`` (a name, optional) the other shapes are those of the initial slide with that title;
                                        only emitted when that slide exists

    ``page_size`` is the ``[width, height]`` assumed when neither the slide nor the document states one.
    """
    document, before = located(state, params)
    if document is None:
        return
    slide = slide_by_title(document, params["title"])
    if not slide:
        return
    page = (int(slide.get("width_100mm") or document.get("page_width_100mm") or params["page_size"][0]),
            int(slide.get("height_100mm") or document.get("page_height_100mm") or params["page_size"][1]))
    yield from picture_checks(slide, params, page)
    original = slide_by_title(before, params["title"]) if before is not None else None
    if original is not None and "shapes_check" in params:
        yield check(params["shapes_check"], shape_signatures(original, without=(IMAGE_SHAPE,))
                    == shape_signatures(slide, without=(IMAGE_SHAPE,)))
