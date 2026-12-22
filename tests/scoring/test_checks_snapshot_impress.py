"""Presentation snapshots: speaker notes and custom slide shows."""
import copy

import pytest

from duplexcua.scoring.checks import snapshot_impress  # noqa: F401 - registers the functions
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
PATH = "/w/talk.deck"
BASE = {"section": "app", "document": PATH}
SOURCE = "source_preservation:" + PATH
NOTES = {"slide_notes": {"Start": "Greet the room", "End": "Thank everyone"}, "notes_slides": ["Start", "End"]}
SHOW = {"show_name": "Short Tour", "show_slides": ["Start", "End"]}


def deck():
    return {"kind": "impress", "shows": {"Full": ["Start", "Middle", "End"]},
            "slides": [{"name": name, "notes": [], "title": name, "hidden": False}
                       for name in ("Start", "Middle", "End")]}


def noted(original, **notes):
    saved = copy.deepcopy(original)
    for slide in saved["slides"]:
        if slide["name"] in notes:
            slide["notes"] = notes[slide["name"]]
    return saved


def run(fn, params, saved, original, live=None):
    opened = {"url": "file://" + PATH, "live": saved if live is None else live, "disk": saved, "modified": False}
    before = {"url": "file://" + PATH, "live": original, "disk": original, "modified": False}
    state = {"app": {"documents": [opened], "files": {}}, "initial": {"app": {"documents": [before], "files": {}}}}
    entry = {"fn": fn, "params": {**BASE, **params}}
    return {c["name"]: c["ok"] for c in RUNNER.run("x", state, [entry], "")["checks"]}


def notes(saved, original=None, **kwargs):
    return run("snapshot_impress.notes_written", NOTES, saved, original or deck(), **kwargs)


def test_notes_written():
    saved = noted(deck(), Start=["Greet the room"], End=["Thank everyone"])
    assert notes(saved) == {"saved_live_matches_disk": True, "notes_and_all_slide_content": True, SOURCE: True}


def test_notes_compare_as_text_without_final_line_breaks():
    name = "notes_and_all_slide_content"
    assert notes(noted(deck(), Start=["greet the room.\r\n"], End=["Thank everyone\n"]))[name] is True
    assert notes(noted(deck(), Start=["Greet the room"]))[name] is False
    assert notes(noted(deck(), Start=["Greet the room", ""], End=["Thank everyone"]))[name] is False
    assert notes(noted(deck(), Start=["Greet the crowd"], End=["Thank everyone"]))[name] is False
    assert notes(noted(deck(), Start=["Greet the room"], End=["Thank everyone"], Middle=["More"]))[name] is False
    retitled = noted(deck(), Start=["Greet the room"], End=["Thank everyone"])
    retitled["slides"][1]["title"] = "Centre"
    assert notes(retitled)[name] is False
    with pytest.raises(AttributeError):
        notes(noted(deck(), Start=[3]))


def test_source_is_preserved_when_only_the_declared_notes_changed():
    assert notes(noted(deck(), Start=["anything"]))[SOURCE] is True
    assert notes(noted(deck(), Middle=["anything"]))[SOURCE] is False
    saved = noted(deck(), Start=["Greet the room"], End=["Thank everyone"])
    assert notes(saved, live=noted(deck(), Start=["Greet"]))[SOURCE] is False
    wider = {**NOTES, "notes_slides": ["Start", "Middle", "End"]}
    assert run("snapshot_impress.notes_written", wider, noted(deck(), Middle=["anything"]), deck())[SOURCE] is True
    assert notes(deck())[SOURCE] is True


def test_three_declared_notes():
    params = {"slide_notes": {**NOTES["slide_notes"], "Middle": "Show the numbers"},
              "notes_slides": ["Start", "Middle", "End"]}
    saved = noted(deck(), Start=["Greet the room"], End=["Thank everyone"], Middle=["show the numbers"])
    assert all(run("snapshot_impress.notes_written", params, saved, deck()).values())
    assert notes(saved)["notes_and_all_slide_content"] is False


def shown(original, name="Short Tour", slides=("Start", "End")):
    saved = copy.deepcopy(original)
    saved["shows"][name] = list(slides)
    return saved


def show(saved, original=None):
    return run("snapshot_impress.custom_show", SHOW, saved, original or deck())


def test_custom_show():
    assert show(shown(deck())) == {"saved_live_matches_disk": True, "custom_show": True,
                                   "slides_order_visibility_preserved": True, SOURCE: True}


def test_custom_show_name_slides_and_other_shows():
    assert show(shown(deck(), "short-tour"))["custom_show"] is True
    assert show(shown(deck(), "Short Tours"))["custom_show"] is False
    assert show(shown(deck(), slides=("End", "Start")))["custom_show"] is False
    assert show(shown(deck(), slides=("Start", "Middle", "End")))["custom_show"] is False
    assert show(deck())["custom_show"] is False
    two = shown(shown(deck()), "Other", ("Start",))
    assert show(two)["custom_show"] is False
    dropped = shown(deck())
    del dropped["shows"]["Full"]
    assert show(dropped)["custom_show"] is False
    assert show(shown(deck()), shown(deck()))["custom_show"] is True      # the show was already there


def test_slides_must_stay_as_they_were():
    hidden = shown(deck())
    hidden["slides"][1]["hidden"] = True
    checks = show(hidden)
    assert checks["slides_order_visibility_preserved"] is False and checks[SOURCE] is False
    reordered = shown(deck())
    reordered["slides"].reverse()
    assert show(reordered)["slides_order_visibility_preserved"] is False
    with pytest.raises(KeyError):
        show({"kind": "impress", "slides": []})


SOMEWHERE = {**NOTES, "required_slide": "Middle"}


def somewhere(saved, original=None, params=SOMEWHERE, **kwargs):
    return tuple(run("snapshot_impress.notes_written_somewhere", params, saved, original or deck(), **kwargs).values())


def test_notes_written_somewhere_is_one_check_on_one_document():
    saved = noted(deck(), Start=["Greet the room"], End=["Thank everyone\n"])
    assert somewhere(saved) == (True, True)
    assert somewhere(noted(deck(), Start=["Greet the room"])) == (False, True)
    assert somewhere(saved, live=deck()) == (False, False)
    assert somewhere(saved, params={**SOMEWHERE, "required_slide": "Appendix"}) == (False, True)
    assert somewhere(noted(saved, Middle=["More"])) == (False, False)
    assert somewhere({**saved, "kind": "calc"}) == (False, False)
