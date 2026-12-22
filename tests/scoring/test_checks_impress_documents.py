"""Finding the document and the slide an Impress check is about; slide and shape signatures."""
import pytest

from duplexcua.scoring.checks.impress_documents import (copy_document, copy_files, failed_when_absent, find_document,
                                                        initial_document, located, positioned)
from duplexcua.scoring.checks.impress_model import (shape_signature, slide_by_title, slide_signature, slide_titles,
                                                    slides_preserved, titles_in_order)
from tests.scoring.impress_support import DECK, TITLES, deck, shape, slide, state


def test_a_document_is_found_by_path_or_by_file_name():
    collected = state(deck(url="file:///other/Deck.odp"), deck())
    assert find_document(collected, DECK) is collected["uno"]["documents"][1]
    assert find_document(collected, "deck.ODP") is collected["uno"]["documents"][0]
    assert find_document(collected, "/work/Other.odp") is None
    assert find_document({"uno": None}, DECK) is None and find_document({"uno": {"documents": None}}, DECK) is None


def test_malformed_document_lists_are_errors():
    with pytest.raises(AttributeError):
        find_document({"uno": "x"}, DECK)
    with pytest.raises(AttributeError):
        find_document({"uno": {"documents": [None]}}, DECK)
    # A document before the malformed entry is still found.
    assert find_document({"uno": {"documents": [deck(), None]}}, DECK) is not None


def test_the_initial_document_needs_an_initial_state():
    collected = state(deck(), initial=[deck()])
    assert initial_document(collected, DECK) is collected["initial"]["uno"]["documents"][0]
    assert initial_document(state(deck(), initial=None), DECK) is None
    assert initial_document({"initial": "x"}, DECK) is None


def test_copy_files_match_in_the_name_tier():
    files = {"Deck v2.odp": {}, "deck-V2.fodp": {}, "Deck v3.odp": {}, "Deck.odp": {}}
    assert copy_files(files, ["Deck v2.odp", "Deck v2.fodp"]) == ["Deck v2.odp", "deck-V2.fodp"]
    assert copy_files([None], ["Deck v2.odp"]) == []
    with pytest.raises(TypeError):
        copy_files(1, ["Deck v2.odp"])


def test_the_copy_is_the_saved_file_then_the_stated_path_then_a_name():
    names = {"copy_names": ["Deck v2.odp", "Deck v2.fodp"]}
    saved, stated, named = (deck(url="file:///work/deck%20V2.odp"), deck(url="file:///work/Deck v2.odp"),
                            deck(url="file:///elsewhere/Deck v2.fodp"))
    collected = state(named, stated, saved, workspace_files={"deck V2.odp": {}})
    assert copy_document(collected, {**names, "workspace_dir": "/work", "copy_path": "/work/Deck v2.odp"}) is saved
    assert copy_document(collected, {**names, "copy_path": "/work/Deck v2.odp"}) is stated
    assert copy_document(collected, names) is stated          # the first document with the first name
    assert copy_document(state(named), names) is named
    assert copy_document(state(deck()), {**names, "workspace_dir": "/work", "copy_path": "/work/Deck v2.odp"}) is None


def test_located_reads_the_initial_state_only_for_an_open_copy():
    broken = {"uno": {"documents": [None]}}
    names = {"copy_names": ["Deck v2.odp"], "source_path": DECK}
    assert located({**state(deck()), "initial": broken}, names) == (None, None)
    with pytest.raises(AttributeError):
        located({**state(deck(url="file:///work/Deck v2.odp")), "initial": broken}, names)
    with pytest.raises(AttributeError):
        located({**state(), "initial": broken}, {"source_path": DECK})
    document, before = located(state(deck(), initial=[deck()]), {"source_path": DECK})
    assert document["url"] == before["url"]


def test_positioned_and_absent_slides():
    collected = state(deck())
    assert positioned(collected, {"source_path": DECK, "position": 3})[2]["title"] == "End"
    assert positioned(collected, {"source_path": DECK, "position": 4})[2] is None
    assert positioned(state(), {"source_path": DECK, "position": 0}) == (None, None, None)
    assert failed_when_absent({}, None, ["a"]) == [] == failed_when_absent({"fail_when_closed": True}, {}, ["a"])
    assert failed_when_absent({"fail_when_closed": True}, None, ["a", "b"]) == [
        {"name": "a", "ok": False}, {"name": "b", "ok": False}]
    assert failed_when_absent({"fail_without_slide": True}, {}, ["a"]) == [{"name": "a", "ok": False}]


def test_titles_and_their_order():
    document = deck()
    document["slides"][1]["title"] = "  Plan \n"
    document["slides"][2]["title"] = None
    assert slide_titles(document) == ["Intro", "Plan", "", "End"]
    assert slide_by_title(document, "Plan") is document["slides"][1] and slide_by_title(document, "plan") is None
    assert titles_in_order(TITLES, TITLES) and not titles_in_order(TITLES[:3], TITLES)
    lowered = ["Intro", "plan.", "Numbers", "End"]
    assert titles_in_order(lowered, TITLES, 1) and not titles_in_order(lowered, TITLES, 2)
    assert not titles_in_order(lowered, TITLES)
    assert not titles_in_order(["Intro", "Plans", "Numbers", "End"], TITLES, 1)


def test_shape_signature():
    base = shape("OutlinerShape", " text ")
    assert shape_signature(base) == shape_signature({**base, "name": "OutlinerShape 7", "text": "text"})
    assert shape_signature(base) != shape_signature({**base, "name": "Other 1"})
    assert shape_signature(base, with_name=False) == shape_signature({**base, "name": "Other 1"}, with_name=False)
    for change in ({"pos": {"x": 1001, "y": 400}}, {"size": {"w": 1, "h": 1}}, {"rotate_angle": 90},
                   {"char_height_pt": 12.0}, {"fill_color": 255}, {"graphic_sha256": "ab"}, {"text": "other"}):
        assert shape_signature(base) != shape_signature({**base, **change}), change
    assert shape_signature({}) == shape_signature({"pos": None, "size": None, "rotate_angle": None})
    with pytest.raises(TypeError):
        shape_signature({"pos": {"x": None}})


def test_slide_signature_fields():
    base = slide("Plan")
    assert slide_signature(base) == slide_signature({**base, "title": " Plan ", "extra": 1})
    for change in ({"bodies": ["x"]}, {"notes": "n"}, {"layout": 2}, {"visible": False}, {"change": 1},
                   {"transition_type": 3}, {"transition_duration": 0.5}, {"animations": [{}]}, {"shapes": []}):
        assert slide_signature(base) != slide_signature({**base, **change}), change
    assert slide_signature({})["layout"] == -1 and slide_signature({})["visible"] is True
    with pytest.raises(AttributeError):
        slide_signature({"bodies": [1]})


def test_slides_preserved():
    before, after = deck(), deck()
    assert slides_preserved(before, after) == (True, [])
    assert slides_preserved(before, after, titles=TITLES)[0]
    assert slides_preserved(before, after, titles=TITLES[::-1])[1]["reason"] == "slide_order_mismatch"
    assert slides_preserved(None, after) == (True, "no_initial_document")
    assert not slides_preserved(None, after, titles=[])[0]
    after["slides"][1]["notes"] = "changed"
    assert slides_preserved(before, after) == (False, [{"title": "Plan", "reason": "slide_changed"}])
    assert slides_preserved(before, after, allowed_titles=["Plan"])[0]
    assert slides_preserved(before, after, allowed_fields={"Plan": ["notes"]})[0]
    assert not slides_preserved(before, after, allowed_fields={"Plan": ["shapes"], "End": ["notes"]})[0]
    del after["slides"][3]
    assert slides_preserved(before, after, allowed_titles=["Plan"]) == (
        False, [{"title": "End", "reason": "slide_missing"}])
    assert slides_preserved(before, after, allowed_titles=["Plan", "End"])[0]


def test_a_skipped_title_hides_every_final_slide_with_it_and_new_slides_do_not_count():
    before, after = deck(), deck()
    after["slides"].insert(2, slide("Extra", notes="new"))
    assert slides_preserved(before, after)[0]
    assert slides_preserved(before, after, skipped_titles={"Plan"}) == (
        False, [{"title": "Plan", "reason": "slide_missing"}])
    # Of two final slides with one title the later one is compared.
    after["slides"].append(slide("Intro", notes="other"))
    assert not slides_preserved(before, after)[0]


def test_slides_after_the_fifth_difference_are_not_read():
    titles = [f"S{i}" for i in range(7)]
    before, after = deck(titles), deck(titles)
    for changed in after["slides"][:5]:
        changed["notes"] = "changed"
    after["slides"][6]["bodies"] = [1]
    assert len(slides_preserved(before, after)[1]) == 5
    after["slides"][0]["notes"] = ""
    with pytest.raises(AttributeError):
        slides_preserved(before, after)
