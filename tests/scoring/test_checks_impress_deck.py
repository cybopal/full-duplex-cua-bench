"""Checks about a presentation as a whole."""
import pytest

from tests.scoring.impress_support import DECK, TITLES, checks, deck, run, slide, state

SOURCE = {"source_path": DECK}
COPY = {"source_path": DECK, "copy_names": ["Deck v2.odp"]}


def test_document_open():
    assert run("impress.document_open", state(deck()), **SOURCE) == {"doc_open": True}
    assert run("impress.document_open", state(), **SOURCE) == {"doc_open": False}


def test_slide_count():
    assert run("impress.slide_count", state(deck()), **SOURCE, name="four", count=4) == {"four": True}
    assert run("impress.slide_count", state(deck()), **SOURCE, name="five", count=5) == {"five": False}
    assert run("impress.slide_count", state(deck(slides=None)), **SOURCE, name="none", count=0) == {"none": True}
    assert run("impress.slide_count", state(), **SOURCE, name="four", count=4) == {}
    assert run("impress.slide_count", state(), **SOURCE, name="four", count=4, fail_when_closed=True) == {
        "four": False}


def test_slide_order_exact_and_with_one_dictated_title():
    spoken = deck(["Intro", "plan", "Numbers", "End"])
    assert run("impress.slide_order", state(deck()), **SOURCE, name="order", titles=TITLES) == {"order": True}
    assert run("impress.slide_order", state(spoken), **SOURCE, name="order", titles=TITLES) == {"order": False}
    assert run("impress.slide_order", state(spoken), **SOURCE, name="order", titles=TITLES, changed_position=1) == {
        "order": True}
    assert run("impress.slide_order", state(deck(TITLES[::-1])), **SOURCE, name="order", titles=TITLES,
               changed_position=1) == {"order": False}
    assert run("impress.slide_order", state(), **SOURCE, name="order", titles=TITLES) == {}
    assert run("impress.slide_order", state(), **SOURCE, name="order", titles=TITLES, fail_when_closed=True) == {
        "order": False}


def test_slide_present():
    assert run("impress.slide_present", state(deck()), **SOURCE, name="has", title="Plan") == {"has": True}
    assert run("impress.slide_present", state(deck()), **SOURCE, name="has", title="Other") == {"has": False}
    assert run("impress.slide_present", state(), **SOURCE, name="has", title="Plan") == {}


def test_slides_preserved_against_the_initial_document():
    kept = state(deck(), initial=[deck()])
    assert run("impress.slides_preserved", kept, **SOURCE, name="kept") == {"kept": True}
    changed = state(deck(), initial=[deck()])
    changed["uno"]["documents"][0]["slides"][2]["bodies"] = ["other"]
    assert run("impress.slides_preserved", changed, **SOURCE, name="kept") == {"kept": False}
    assert run("impress.slides_preserved", changed, **SOURCE, name="kept", allowed_titles=["Numbers"]) == {
        "kept": True}
    assert run("impress.slides_preserved", changed, **SOURCE, name="kept",
               allowed_fields={"Numbers": ["bodies"]}) == {"kept": True}
    assert run("impress.slides_preserved", state(initial=[deck()]), **SOURCE, name="kept") == {}


def test_slides_preserved_with_an_exact_order():
    moved = state(deck(TITLES[::-1]), initial=[deck()])
    assert run("impress.slides_preserved", moved, **SOURCE, name="kept") == {"kept": True}
    assert run("impress.slides_preserved", moved, **SOURCE, name="kept", titles=TITLES) == {"kept": False}
    assert run("impress.slides_preserved", moved, **SOURCE, name="kept", titles=TITLES[::-1]) == {"kept": True}


def test_the_slide_at_the_skipped_position_is_not_compared():
    retitled = state(deck(["Intro", "Plan", "Plan", "End"]), initial=[deck(["Intro", "Plan", "End"])])
    retitled["uno"]["documents"][0]["slides"][2]["notes"] = "new"
    assert run("impress.slides_preserved", retitled, **SOURCE, name="kept") == {"kept": False}
    titles = ["Intro", "Plan", "Plan B", "End"]
    renamed = state(deck(titles), initial=[deck(titles)])
    renamed["uno"]["documents"][0]["slides"][2]["notes"] = "new"
    assert run("impress.slides_preserved", renamed, **SOURCE, name="kept") == {"kept": False}
    assert run("impress.slides_preserved", renamed, **SOURCE, name="kept", skip_position=2) == {"kept": False}
    assert run("impress.slides_preserved", renamed, **SOURCE, name="kept", skip_position=2,
               allowed_titles=["Plan B"]) == {"kept": True}
    assert run("impress.slides_preserved", renamed, **SOURCE, name="kept", skip_position=9) == {"kept": False}


def test_without_an_initial_document_only_the_order_is_judged_unless_it_is_required():
    alone = state(deck(), initial=None)
    assert run("impress.slides_preserved", alone, **SOURCE, name="kept") == {"kept": True}
    assert run("impress.slides_preserved", alone, **SOURCE, name="kept", titles=TITLES[:2]) == {"kept": False}
    required = checks("impress.slides_preserved", alone, **SOURCE, name="kept", initial_required=True)
    assert required == [
        {"name": "kept", "ok": False, "detail": "missing initial document", "evidence_missing": True}]
    assert "evidence_missing" not in checks("impress.slides_preserved", state(deck(), initial=[deck()]), **SOURCE,
                                            name="kept", initial_required=True)[0]


def test_slides_preserved_together_with_an_order():
    spoken = state(deck(["Intro", "plan", "Numbers", "End"]), initial=[deck(["Intro", "Numbers", "End"])])
    params = dict(SOURCE, name="restored", skip_position=1)
    assert run("impress.slides_preserved", spoken, **params, ordered_as=TITLES, changed_position=1) == {
        "restored": True}
    assert run("impress.slides_preserved", spoken, **params, ordered_as=TITLES) == {"restored": False}
    assert run("impress.slides_preserved", spoken, **params, ordered_as=TITLES[:3]) == {"restored": False}
    closed = state(initial=[deck()])
    assert run("impress.slides_preserved", closed, **params, ordered_as=[], fail_when_closed=True) == {
        "restored": False}
    missing = checks("impress.slides_preserved", state(initial=None), **params, fail_when_closed=True,
                     initial_required=True)
    assert missing[0]["ok"] is False and missing[0]["evidence_missing"] is True


def test_a_copy_is_compared_with_the_source_and_may_fail_when_closed():
    copied = deck(url="file:///work/Deck v2.odp")
    copied["slides"][0]["title"] = "New intro"
    collected = state(deck(), copied, initial=[deck()])
    assert run("impress.slides_preserved", collected, **COPY, name="kept") == {"kept": False}
    assert run("impress.slides_preserved", collected, **COPY, name="kept", allowed_titles=["Intro"]) == {"kept": True}
    assert run("impress.slides_preserved", state(deck(), initial=[deck()]), **COPY, name="kept") == {}
    assert run("impress.slides_preserved", state(deck(), initial=[deck()]), **COPY, name="kept",
               fail_when_closed=True) == {"kept": False}
    assert run("impress.slide_count", collected, **COPY, name="four", count=4) == {"four": True}


def test_unreadable_states_are_errors():
    broken = state(deck())
    broken["uno"]["documents"][0]["slides"][1] = None
    for fn, params in (("impress.slide_order", {"name": "n", "titles": TITLES}),
                       ("impress.slide_present", {"name": "n", "title": "End"}),
                       ("impress.slides_preserved", {"name": "n"})):
        with pytest.raises(AttributeError):
            run(fn, broken, **SOURCE, **params)
    with pytest.raises(AttributeError):
        run("impress.slide_count", {**state(), "initial": {"uno": {"documents": [3]}}}, **SOURCE, name="n", count=1)
    with pytest.raises(KeyError):
        run("impress.document_open", state(deck()))
    bad_body = state(deck(), initial=[deck()])
    bad_body["initial"]["uno"]["documents"][0]["slides"][0]["bodies"] = [slide("x")]
    with pytest.raises(AttributeError):
        run("impress.slides_preserved", bad_body, **SOURCE, name="n")
