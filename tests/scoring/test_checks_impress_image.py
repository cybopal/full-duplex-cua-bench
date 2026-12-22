"""Checks about a picture placed on a slide."""
import pytest

from duplexcua.scoring.checks.impress_image import text_height
from tests.scoring.impress_support import DECK, PAGE, deck, run, shape, state

WIDTH = 5644          # 160 pt in 1/100 mm
PARAMS = dict(source_path=DECK, title="Plan", alt_text="A blue chart", width_pt=160.0, width_check="width_160pt",
              page_size=[20000, 10000], expected_px=[320, 160], expected_graphic_sha256="feed", shapes_check="others")
NAMES = ("has_single_image", "image_identity_and_uncropped", "image_alt_text", "width_160pt", "aspect_ratio_preserved",
         "no_rotation", "horizontally_centered", "within_page_bounds", "no_text_overlap", "others")
HELD = dict.fromkeys(NAMES, True)


def picture(**more):
    return shape("GraphicObjectShape", x=(PAGE[0] - WIDTH) // 2, y=4000, w=WIDTH, h=WIDTH // 2, title="A blue chart",
                 description="", graphic_size_px={"w": 320, "h": 160}, graphic_sha256="feed",
                 graphic_crop={"top": 0, "bottom": 0, "left": 0, "right": 0}, **more)


def placed(*pictures, body="Short"):
    document = deck()
    target = document["slides"][1]
    target["shapes"][1].update(text=body, y=2000, h=1500)
    target["shapes"].extend(pictures)
    return state(document, initial=[deck()]), target


def outcome(*pictures, params=PARAMS, **changes):
    collected, target = placed(*pictures)
    if pictures:
        target["shapes"][3].update(changes)
    collected["initial"]["uno"]["documents"][0]["slides"][1]["shapes"][1].update(text="Short", y=2000, h=1500)
    return run("impress.slide_picture", collected, **params)


def failing(*names):
    return {**HELD, **dict.fromkeys(names, False)}


def test_a_placed_picture():
    assert outcome(picture()) == HELD
    assert list(outcome(picture())) == list(NAMES)


def test_no_picture_or_several():
    assert outcome() == {**dict.fromkeys(NAMES[:-1], False), "others": True}
    assert outcome(picture(), picture()) == failing("has_single_image")


def test_identity():
    assert outcome(picture(), graphic_size_px=None) == failing("image_identity_and_uncropped", "aspect_ratio_preserved")
    assert outcome(picture(), graphic_size_px={"w": 0, "h": 160}) == failing("image_identity_and_uncropped",
                                                                             "aspect_ratio_preserved")
    assert outcome(picture(), graphic_crop={"top": 5}) == failing("image_identity_and_uncropped")
    assert outcome(picture(), graphic_size_px={"w": 640, "h": 320}) == failing("image_identity_and_uncropped")
    assert outcome(picture(), graphic_sha256="beef") == failing("image_identity_and_uncropped")
    free = {k: v for k, v in PARAMS.items() if k not in ("expected_px", "expected_graphic_sha256")}
    assert outcome(picture(), params=free, graphic_sha256="beef", graphic_size_px={"w": 640, "h": 320}) == HELD


def test_description_in_the_text_tier_without_a_final_full_stop():
    assert outcome(picture(), title=" a blue  chart ") == HELD
    assert outcome(picture(), title="", description="A blue chart") == HELD
    assert outcome(picture(), title="A blue chart.") == failing("image_alt_text")
    assert outcome(picture(), title="A red chart") == failing("image_alt_text")
    assert outcome(picture(), title=None, description=None) == failing("image_alt_text")


def test_size_rotation_and_position():
    assert outcome(picture(), size={"w": WIDTH + 250, "h": (WIDTH + 250) // 2}) == HELD
    assert outcome(picture(), size={"w": WIDTH + 300, "h": (WIDTH + 300) // 2}) == failing("width_160pt")
    assert outcome(picture(), size={"w": WIDTH, "h": WIDTH}) == failing("aspect_ratio_preserved")
    assert outcome(picture(), size={"w": WIDTH, "h": 0}) == failing("aspect_ratio_preserved")
    assert outcome(picture(), rotate_angle=900) == failing("no_rotation")
    assert outcome(picture(), rotate_angle=None) == HELD
    assert outcome(picture(), pos={"x": 7500, "y": 4000}) == failing("horizontally_centered")
    assert outcome(picture(), pos={"x": 7178, "y": 7300}) == failing("within_page_bounds")
    assert outcome(picture(), pos={"x": 7178, "y": 7200}) == HELD


def test_the_picture_must_not_cover_text_or_a_rectangle():
    assert outcome(picture(), pos={"x": 7178, "y": 3000}) == failing("no_text_overlap")
    collected, target = placed(picture())
    target["shapes"][2].update(pos={"x": 9000, "y": 5000})          # the rectangle, under the picture
    assert run("impress.slide_picture", collected, **PARAMS)["no_text_overlap"] is False
    collected, target = placed(picture())
    target["shapes"][1].update(text="", pos={"x": 1000, "y": 3900})  # an empty placeholder covers nothing
    assert run("impress.slide_picture", collected, **PARAMS)["no_text_overlap"] is True


def test_text_height_is_an_estimate_capped_by_the_placeholder():
    assert text_height(shape("OutlinerShape", "", h=5000)) == 0
    assert text_height(shape("OutlinerShape", "one line", h=5000, char_height_pt=20.0)) == 1473
    assert text_height(shape("OutlinerShape", "one\ntwo\n" + "x" * 47, h=9000, char_height_pt=20.0)) == 4542
    assert text_height(shape("OutlinerShape", "one line", h=900)) == 900
    assert text_height({"text": "x", "size": {"h": 5000}}) == 1677          # the default character height


def test_the_other_shapes_are_compared_with_the_initial_slide():
    collected, target = placed(picture(), body="About plan")
    target["shapes"][2]["size"]["w"] += 10
    assert run("impress.slide_picture", collected, **PARAMS)["others"] is False
    del collected["initial"]
    assert "others" not in run("impress.slide_picture", collected, **PARAMS)
    unnamed = {k: v for k, v in PARAMS.items() if k != "shapes_check"}
    assert "others" not in run("impress.slide_picture", placed(picture())[0], **unnamed)


def test_the_page_size_comes_from_the_slide_then_the_document_then_the_parameters():
    collected, target = placed(picture())
    del target["width_100mm"]
    assert run("impress.slide_picture", collected, **PARAMS)["horizontally_centered"] is True
    assert run("impress.slide_picture", collected, **{**PARAMS, "page_size": [30000, 10000]})[
        "horizontally_centered"] is False
    collected["uno"]["documents"][0]["page_width_100mm"] = 20000
    assert run("impress.slide_picture", collected, **{**PARAMS, "page_size": [30000, 10000]})[
        "horizontally_centered"] is True


def test_nothing_without_the_document_or_the_slide_and_errors():
    assert run("impress.slide_picture", state(), **PARAMS) == {}
    assert run("impress.slide_picture", state(deck()), **{**PARAMS, "title": "Gone"}) == {}
    with pytest.raises(TypeError):
        outcome(picture(), size={"w": None, "h": 1})
    with pytest.raises(ValueError):
        outcome(picture(), graphic_size_px={"w": "wide", "h": 1})
    collected, target = placed(picture())
    target["height_100mm"] = "tall"
    with pytest.raises(ValueError):
        run("impress.slide_picture", collected, **PARAMS)
