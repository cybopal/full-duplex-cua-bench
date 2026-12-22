"""Footnotes, links, tracked changes and comments."""
import pytest

from duplexcua.scoring.checks import writer_annotations as annotations
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
PATH = "/Users/admin/Desk/Plan.odt"
DOC = {"source_path": PATH, "source_file": "Plan.odt"}


def portion(text, link="", kind="Text"):
    return {"type": kind, "text": text, "hyperlink_url": link}


def document(**parts):
    return {"url": "file://" + PATH, **parts}


def state(final, initial=None):
    st = {"uno": {"documents": [final] if final else []}}
    if initial is not None:
        st["initial"] = {"uno": {"documents": [initial]}}
    return st


def run(fn, st, **params):
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", st, [{"fn": fn, "params": {**DOC, **params}}], "")["checks"]]


def test_links_join_neighbouring_portions_with_one_url():
    doc = {"paragraphs": [
        {"plain_text": "see the map here",
         "portions": [portion("see "), portion("the ", "u1"), portion("map", "u1"), portion(" here")]},
        {"plain_text": "ab", "portions": [portion("a", "u1"), portion("b", "u2")]},
        {"plain_text": "cd", "portions": [portion("c", "u3"), portion("1", "u3", kind="Footnote"), portion("d", "u3")]},
        {"plain_text": "", "portions": None},
    ]}
    assert annotations.links(doc) == [
        {"para": "see the map here", "text": "the map", "url": "u1"},
        {"para": "ab", "text": "a", "url": "u1"}, {"para": "ab", "text": "b", "url": "u2"},
        {"para": "cd", "text": "c", "url": "u3"}, {"para": "cd", "text": "d", "url": "u3"}]
    assert annotations.links({}) == []


LINK = {"link_text": "the map", "link_url": "u1", "link_paragraph": "see the map", "name": "one_link"}


def link(st):
    return run("writer.single_link", st, **LINK)


def linked(*portions, text="see the map"):
    return state(document(paragraphs=[{"plain_text": text, "portions": list(portions)},
                                      {"plain_text": "x", "portions": [portion("x")]}]))


def test_single_link():
    assert link(linked(portion("see "), portion("the ", "u1"), portion("map", "u1"))) == [("one_link", True)]
    assert link(linked(portion("see "), portion("the map", "u2"))) == [("one_link", False)]
    assert link(linked(portion("see the map", "u1"))) == [("one_link", False)]
    assert link(linked(portion("the map", "u1"), text="the map")) == [("one_link", False)]
    assert link(linked(portion("see "), portion("the map", "u1"), portion("!", "u2"))) == [("one_link", False)]
    assert link(linked(portion("see the map"))) == [("one_link", False)]
    assert link(state(None)) == []


FOOTNOTE = {"footnote_text": "Source: the survey", "anchor_paragraph": "Figures follow",
            "kept_footnote_text": "Earlier note",
            "footnote_count": 2, "added_check": "added", "kept_check": "kept"}
OLD = {"text": "Earlier note", "anchor_paragraph": "Intro1", "prefix_text": "Intro", "at_paragraph_end": True}
NEW = {"text": " source: the survey ", "anchor_paragraph": "Figures follow2", "prefix_text": "Figures follow",
       "at_paragraph_end": True}


def added(st):
    return run("writer.footnote_added", st, **FOOTNOTE)


def footnotes(*final, initial=(OLD,)):
    return state(document(footnotes=list(final)), document(footnotes=list(initial)))


def test_footnote_added_and_the_old_one_kept():
    assert added(footnotes(OLD, NEW)) == [("added", True), ("kept", True)]
    assert added(footnotes(NEW, OLD, initial=())) == [("added", True), ("kept", True)]
    assert added(state(document(footnotes=[OLD, NEW]))) == [("added", True), ("kept", True)]
    assert added(state(None)) == []


def test_the_added_footnote_must_read_right_at_the_end_of_the_right_paragraph():
    for change in ({"text": "Source: a survey"}, {"anchor_paragraph": "Other"}, {"at_paragraph_end": False},
                   {"at_paragraph_end": 1}):
        assert added(footnotes(OLD, {**NEW, **change})) == [("added", False), ("kept", True)], change
    assert added(footnotes(OLD)) == [("added", False), ("kept", False)]


def test_the_kept_footnote_must_read_the_same_in_the_same_place_among_the_expected_number():
    assert added(footnotes({**OLD, "text": "earlier note"}, NEW))[1] == ("kept", False)
    assert added(footnotes({**OLD, "text": " Earlier note\n"}, NEW))[1] == ("kept", True)
    assert added(footnotes({**OLD, "prefix_text": "Moved"}, NEW))[1] == ("kept", False)
    unplaced = ({"text": "Earlier note"},)
    assert added(footnotes({**OLD, "prefix_text": "Moved"}, NEW, initial=unplaced))[1] == ("kept", True)
    assert added(footnotes(OLD, NEW, NEW)) == [("added", True), ("kept", False)]
    assert added(footnotes(NEW, NEW)) == [("added", True), ("kept", False)]


def test_unreadable_footnotes():
    with pytest.raises(AttributeError):
        added(footnotes({**NEW, "text": None}))
    with pytest.raises(AttributeError):
        added(footnotes(OLD, NEW, initial=("x",)))
    with pytest.raises(TypeError):
        added(footnotes({**NEW, "anchor_paragraph": None}))


CHANGES = {"resolved_texts": ["June", "July"], "pending_text": "Keep this pending", "name": "changes"}


def tracked(st):
    return run("writer.tracked_changes", st, **CHANGES)


def changes(*rows):
    return state(document(redlines=list(rows)))


def test_tracked_changes():
    pending = {"type": "Insert", "text": " Keep this pending."}
    assert tracked(changes(pending)) == [("changes", True)]
    assert tracked(changes()) == [("changes", False)]
    assert tracked(changes(pending, {"text": "Starts in July."})) == [("changes", False)]
    assert tracked(changes({"text": "June"}, pending)) == [("changes", False)]
    assert tracked(changes({"type": "Delete"}, {"text": "keep this pending"})) == [("changes", False)]
    assert tracked(state(None)) == []
    with pytest.raises(TypeError):
        tracked(changes({"text": None}))


COMMENT = {"comment_text": "Checked twice", "anchor_sentence": "It starts in July.", "name": "comment"}


def comment(st):
    return run("writer.single_comment", st, **COMMENT)


def comments(*rows):
    return state(document(comments=list(rows)))


def test_single_comment():
    good = {"content": " checked  twice ", "anchor_text": "It starts in July."}
    assert comment(comments(good)) == [("comment", True)]
    assert comment(comments({**good, "anchor_text": " It starts in July "})) == [("comment", True)]
    assert comment(comments({**good, "anchor_text": "It starts in July. Then"})) == [("comment", False)]
    assert comment(comments({**good, "anchor_text": "July"})) == [("comment", False)]
    assert comment(comments({"anchor_text": "It starts in July."})) == [("comment", False)]
    assert comment(comments({**good, "content": "Checked"})) == [("comment", False)]
    assert comment(comments(good, good)) == [("comment", False)]
    assert comment(comments()) == [("comment", False)]
    assert comment(state(None)) == []
    with pytest.raises(AttributeError):
        comment(comments({"content": None}))
