"""Checks about one slide of a presentation."""
import pytest

from tests.scoring.impress_support import DECK, deck, run, shape, state

AT = {"source_path": DECK, "position": 1}
ABSENT = {"fail_when_closed": True, "fail_without_slide": True}
DUPLICATE = dict(source_path=DECK, position=2, source_check="source", bodies=["About plan"], copy_check="copy",
                 notes_check="notes", notes="Plan notes", shapes_check="shapes")


def edited(**fields):
    document = deck()
    document["slides"][1].update(fields)
    return state(document, initial=[deck()])


def test_slide_title_in_the_text_tier():
    assert run("impress.slide_title", edited(), **AT, name="title", title="Plan") == {"title": True}
    assert run("impress.slide_title", edited(title=" the plan. "), **AT, name="title", title="The Plan") == {
        "title": True}
    assert run("impress.slide_title", edited(title="Plans"), **AT, name="title", title="Plan") == {"title": False}
    assert run("impress.slide_title", edited(title=None), **AT, name="title", title="Plan") == {"title": False}


@pytest.mark.parametrize("fn, params", [("impress.slide_title", {"title": "Plan"}),
                                        ("impress.slide_notes", {"notes": ""}),
                                        ("impress.slide_layout", {"layout": 1}),
                                        ("impress.retitled_slide_preserved", {"body_text": "plan"})])
def test_a_missing_slide_or_document_says_nothing_unless_asked_to_fail(fn, params):
    short, closed = state(deck(["Intro"])), state()
    assert run(fn, short, **AT, name="n", **params) == {} == run(fn, closed, **AT, name="n", **params)
    assert run(fn, short, **AT, name="n", **params, **ABSENT) == {"n": False}
    assert run(fn, closed, **AT, name="n", **params, **ABSENT) == {"n": False}
    assert run(fn, short, **AT, name="n", **params, fail_when_closed=True) == {}
    assert run(fn, closed, **AT, name="n", **params, fail_without_slide=True) == {}
    assert run(fn, state(deck()), **AT, name="n", **params) == {"n": True}


def test_slide_notes_and_layout():
    assert run("impress.slide_notes", edited(notes=" Say hello \n"), **AT, name="notes", notes="Say hello") == {
        "notes": True}
    assert run("impress.slide_notes", edited(notes="say hello"), **AT, name="notes", notes="Say hello") == {
        "notes": False}
    assert run("impress.slide_layout", edited(layout=3), **AT, name="layout", layout=3) == {"layout": True}
    assert run("impress.slide_layout", edited(layout=None), **AT, name="layout", layout=3) == {"layout": False}


def test_a_retitled_slide_keeps_everything_else():
    params = dict(AT, name="kept", body_text="About plan")
    retitled = edited(title="New plan")
    retitled["uno"]["documents"][0]["slides"][1]["shapes"][0]["text"] = "New plan"
    assert run("impress.retitled_slide_preserved", retitled, **params) == {"kept": True}
    assert run("impress.retitled_slide_preserved", edited(visible=False), **params) == {"kept": False}
    assert run("impress.retitled_slide_preserved", edited(bodies=["Else"]), **params) == {"kept": False}
    assert run("impress.retitled_slide_preserved", edited(notes="added"), **params) == {"kept": False}
    for index, change in ((1, {"text": "x"}), (2, {"pos": {"x": 0, "y": 0}}), (0, {"char_height_pt": 10.0}),
                          (0, {"size": {"w": 5, "h": 5}})):
        moved = edited()
        moved["uno"]["documents"][0]["slides"][1]["shapes"][index].update(change)
        assert run("impress.retitled_slide_preserved", moved, **params) == {"kept": False}, change


def test_a_retitled_slide_without_an_initial_slide_is_judged_on_its_own():
    params = dict(AT, name="kept", body_text="About plan")
    lone = edited(notes="anything")
    lone["initial"]["uno"]["documents"][0]["slides"] = lone["initial"]["uno"]["documents"][0]["slides"][:1]
    assert run("impress.retitled_slide_preserved", lone, **params) == {"kept": True}
    del lone["initial"]
    assert run("impress.retitled_slide_preserved", lone, **params) == {"kept": True}
    hidden = edited(visible=False, bodies=[3])          # the texts of a hidden slide are not read
    assert run("impress.retitled_slide_preserved", hidden, **params) == {"kept": False}
    with pytest.raises(TypeError):
        run("impress.retitled_slide_preserved", edited(bodies=[3]), **params)


def duplicated(**fields):
    document = deck(["Intro", "Plan", "Plan copy", "End"])
    document["slides"][2].update({"bodies": ["About plan"], "notes": "Plan notes", **fields})
    document["slides"][2]["shapes"][1]["text"] = "About plan"
    return state(document)


def test_duplicated_slide():
    held = {"source": True, "copy": True, "notes": True, "shapes": True}
    assert run("impress.duplicated_slide", duplicated(), **DUPLICATE) == held
    assert run("impress.duplicated_slide", duplicated(), **{**DUPLICATE, "bodies": ["Else"]}) == {
        **held, "source": False}
    for change in ({"visible": False}, {"bodies": ["About plan", ""]}, {"layout": 2}):
        assert run("impress.duplicated_slide", duplicated(**change), **DUPLICATE) == {**held, "copy": False}, change
    assert run("impress.duplicated_slide", duplicated(notes=""), **DUPLICATE) == {**held, "notes": False}


def test_duplicated_slide_shapes():
    held = {"source": True, "copy": True, "notes": True, "shapes": True}
    renamed = duplicated()
    for item in renamed["uno"]["documents"][0]["slides"][2]["shapes"]:
        item["name"] = "Copy of " + item["name"]
    assert run("impress.duplicated_slide", renamed, **DUPLICATE) == held
    moved = duplicated()
    moved["uno"]["documents"][0]["slides"][2]["shapes"][2]["pos"] = {"x": 1, "y": 1}
    assert run("impress.duplicated_slide", moved, **DUPLICATE) == {**held, "shapes": False}
    restyled = duplicated()
    restyled["uno"]["documents"][0]["slides"][2]["shapes"][0]["char_height_pt"] = 12.0
    assert run("impress.duplicated_slide", restyled, **DUPLICATE) == {**held, "shapes": False}
    bare = duplicated()
    for item in bare["uno"]["documents"][0]["slides"][1:3]:
        item["shapes"] = [shape(text=item["title"])]
    assert run("impress.duplicated_slide", bare, **DUPLICATE) == {**held, "shapes": False}


def test_duplicated_slide_needs_the_slide_and_the_document():
    failed = {"source": False, "copy": False, "notes": False, "shapes": False}
    assert run("impress.duplicated_slide", state(deck(["Intro", "Plan"])), **DUPLICATE) == failed
    assert run("impress.duplicated_slide", state(), **DUPLICATE) == {}
    broken = duplicated()
    broken["uno"]["documents"][0]["slides"][2]["bodies"] = [3]
    with pytest.raises(AttributeError):
        run("impress.duplicated_slide", broken, **DUPLICATE)
