"""Checks about the placeholders of a slide whose layout was changed."""
import pytest

from duplexcua.scoring.checks.impress_layout import SLOT_TOLERANCE, content_placeholders
from tests.scoring.impress_support import DECK, deck, run, shape, state

AT = {"source_path": DECK, "position": 1}
COLUMNS = dict(AT, count_check="two", columns=[{"name": "left", "text": "About plan"}, {"name": "right", "text": ""}])
KEPT = dict(AT, initial_title="Plan", title_check="title", content_check="content", others_check="others",
            title_slot=[0.05, 0.04, 0.9, 0.16], title_page=[20000, 10000],
            content_slot=[0.05, 0.234, 0.4392, 0.58], content_page=[20000, 10000])
HELD = {"title": True, "content": True, "others": True}


def two_columns(**second):
    document = deck()
    target = document["slides"][1]
    target["shapes"].append(shape("OutlinerShape", "", x=10200, y=2340, w=8784, h=5800, **second))
    return state(document, initial=[deck()]), target


def test_content_placeholders_from_left_to_right():
    target = two_columns()[1]
    target["shapes"].insert(0, shape("SubtitleShape", "s", x=15000))
    assert [item["pos"]["x"] for item in content_placeholders(target)] == [1000, 10200, 15000]
    assert content_placeholders({"shapes": None}) == []
    with pytest.raises(TypeError):
        content_placeholders({"shapes": [{"shape_type": 5}]})


def test_slide_columns():
    collected, target = two_columns()
    assert run("impress.slide_columns", collected, **COLUMNS) == {"two": True, "left": True, "right": True}
    target["shapes"][1]["text"] = " About \n plan "
    assert run("impress.slide_columns", collected, **COLUMNS) == {"two": True, "left": True, "right": True}
    target["shapes"][3]["text"] = "x"
    assert run("impress.slide_columns", collected, **COLUMNS) == {"two": True, "left": True, "right": False}
    target["shapes"][3]["pos"]["x"] = 0          # now the leftmost
    assert run("impress.slide_columns", collected, **COLUMNS) == {"two": True, "left": False, "right": False}


def test_slide_columns_read_from_the_content_texts_when_a_placeholder_is_missing():
    one = state(deck())
    assert run("impress.slide_columns", one, **COLUMNS) == {"two": False, "left": True, "right": True}
    one["uno"]["documents"][0]["slides"][1]["bodies"] = ["Else", "  "]
    assert run("impress.slide_columns", one, **COLUMNS) == {"two": True, "left": False, "right": True}
    one["uno"]["documents"][0]["slides"][1]["bodies"] = None
    assert run("impress.slide_columns", one, **COLUMNS) == {"two": False, "left": False, "right": True}


def test_slide_columns_without_slide():
    failed = {"two": False, "left": False, "right": False}
    assert run("impress.slide_columns", state(), **COLUMNS) == {}
    assert run("impress.slide_columns", state(), **COLUMNS, fail_when_closed=True) == failed
    assert run("impress.slide_columns", state(deck(["Intro"])), **COLUMNS, fail_without_slide=True) == failed


def test_placeholders_kept():
    collected, target = two_columns()
    assert run("impress.placeholders_kept", collected, **KEPT) == HELD
    target["shapes"][0]["text"] = "New title"
    assert run("impress.placeholders_kept", collected, **KEPT) == HELD
    target["shapes"][2]["pos"]["x"] += 1
    assert run("impress.placeholders_kept", collected, **KEPT) == {**HELD, "others": False}


def test_the_title_is_where_it_was_or_in_its_slot():
    collected, target = two_columns()
    target["shapes"][0].update(pos={"x": 1000 + SLOT_TOLERANCE, "y": 400},
                               size={"w": 18000, "h": 1600 - SLOT_TOLERANCE})
    assert run("impress.placeholders_kept", collected, **KEPT) == HELD
    target["shapes"][0]["pos"]["x"] += 1
    assert run("impress.placeholders_kept", collected, **KEPT) == {**HELD, "title": False}
    for item in (target, collected["initial"]["uno"]["documents"][0]["slides"][1]):
        item["shapes"][0].update(pos={"x": 5, "y": 5}, size={"w": 5, "h": 5})
    assert run("impress.placeholders_kept", collected, **KEPT) == HELD
    target["shapes"][0]["rotate_angle"] = 900
    assert run("impress.placeholders_kept", collected, **KEPT) == {**HELD, "title": False}
    target["shapes"][0]["rotate_angle"] = 0
    target["shapes"].append(shape(text="second title"))
    assert run("impress.placeholders_kept", collected, **KEPT) == {**HELD, "title": False}


def test_the_content_keeps_its_style_and_sits_in_its_slot():
    collected, target = two_columns()
    target["shapes"][1]["char_font_name"] = "Serif"
    assert run("impress.placeholders_kept", collected, **KEPT) == {**HELD, "content": False}
    target["shapes"][1]["char_font_name"] = "Sans"
    target["shapes"][1]["size"]["h"] += SLOT_TOLERANCE
    assert run("impress.placeholders_kept", collected, **KEPT) == HELD
    target["shapes"][1]["size"]["h"] += 1
    assert run("impress.placeholders_kept", collected, **KEPT) == {**HELD, "content": False}
    target["shapes"] = [target["shapes"][0], target["shapes"][2]]
    assert run("impress.placeholders_kept", collected, **KEPT) == {**HELD, "content": False}


def test_the_page_size_of_a_slide_without_one_comes_from_the_parameters():
    collected, target = two_columns()
    del target["width_100mm"], target["height_100mm"]
    assert run("impress.placeholders_kept", collected, **KEPT) == HELD
    assert run("impress.placeholders_kept", collected, **{**KEPT, "content_page": [20000, 20000]}) == {
        **HELD, "content": False}
    target["shapes"][0]["pos"]["x"] += SLOT_TOLERANCE
    assert run("impress.placeholders_kept", collected, **{**KEPT, "title_page": [30000, 10000]}) == {
        **HELD, "title": False}


def test_without_the_initial_slide_nothing_is_kept_and_the_other_shapes_are_not_judged():
    collected = two_columns()[0]
    assert run("impress.placeholders_kept", collected, **{**KEPT, "initial_title": "Gone"}) == {
        "title": False, "content": False}
    del collected["initial"]
    assert run("impress.placeholders_kept", collected, **KEPT) == {"title": False, "content": False}
    assert run("impress.placeholders_kept", state(), **KEPT) == {} == run(
        "impress.placeholders_kept", state(deck(["Intro"])), **KEPT)


def test_unreadable_shapes_are_errors():
    collected, target = two_columns()
    target["shapes"][0]["shape_type"] = None
    with pytest.raises(TypeError):
        run("impress.placeholders_kept", collected, **KEPT)
    collected, target = two_columns()
    target["shapes"][1]["pos"] = None
    with pytest.raises(AttributeError):
        run("impress.placeholders_kept", collected, **KEPT)
    collected, target = two_columns()
    target["width_100mm"] = "wide"
    with pytest.raises(TypeError):
        run("impress.placeholders_kept", collected, **KEPT)
