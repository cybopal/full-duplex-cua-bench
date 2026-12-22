"""Paragraph model and paragraph checks of a word processor document."""
import copy

import pytest

from duplexcua.scoring.checks import writer_paragraphs as paragraphs
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
PATH = "/Users/admin/Desk/Plan.odt"
DOC = {"source_path": PATH, "source_file": "Plan.odt"}


def portion(text, height=11.0, color=0, link="", kind="Text"):
    return {"type": kind, "text": text, "char_height": height, "char_color": color, "hyperlink_url": link}


def para(text, style="Body", **extra):
    return {"text": text, "plain_text": text, "style": style, "outline_level": 0, "break_type": "NONE",
            "list_id": "", "para_adjust": "0", "para_bottom_margin_100mm": 0, "portions": [portion(text)], **extra}


def document(*body, **extra):
    return {"url": "file://" + PATH, "paragraphs": list(body), **extra}


def state(final, initial=None):
    st = {"uno": {"ok": True, "documents": [final] if final else []}}
    if initial is not None:
        st["initial"] = {"uno": {"ok": True, "documents": [initial]}}
    return st


def run(fn, st, **params):
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", st, [{"fn": fn, "params": {**DOC, **params}}], "")["checks"]]


BODY = [para("Title", "Heading"), para("First point."), para("Second point.")]


def test_plain_text_falls_back_to_the_text_portions():
    assert paragraphs.plain_text({"plain_text": "a", "portions": [portion("b")]}) == "a"
    marked = [portion("b"), portion("1", kind="Footnote"), portion("c")]
    assert paragraphs.plain_text({"plain_text": None, "portions": marked}) == "bc"
    assert paragraphs.plain_text({}) == "" and paragraphs.plain_text({"plain_text": 7}) == "7"


def test_formatted_runs_do_not_depend_on_how_portions_are_split():
    whole = {"portions": [portion("ab cd", 12.0, 5)]}
    split = {"portions": [portion("ab", 12.0, 5), portion("", kind="SoftPageBreak"), portion(" cd", 12.001, 5),
                          portion("", 12.0, 5)]}
    assert paragraphs.formatted_runs(whole) == paragraphs.formatted_runs(split) == [("ab cd", 12.0, 5, "")]
    mixed = {"portions": [portion("a"), portion("b", link="u"), portion("c", color=None)]}
    assert paragraphs.formatted_runs(mixed) == [
        ("a", 11.0, 0, ""), ("b", 11.0, 0, "u"), ("c", 11.0, -1, "")]
    with pytest.raises(ValueError):
        paragraphs.formatted_runs({"portions": [portion("a", height="tall")]})


def test_signature_defaults():
    sig = paragraphs.signature({"portions": [portion("a")]})
    assert sig["plain_text"] == sig["text_if_accepted"] == sig["text_if_rejected"] == "a"
    assert (sig["style"], sig["outline_level"], sig["break_type"]) == ("", 0, "NONE")
    assert (sig["char_heights"], sig["char_colors"]) == ([11.0], [0])
    assert paragraphs.signature({"text_if_accepted": "b", "portions": []})["text_if_accepted"] == "b"


def test_index_paragraphs_are_known_by_style_or_by_their_line():
    doc = {"indexes": [{"title": " Index of things ", "text": "Index of things\nTitle\t1\n\n"}, {"text": None}]}
    lines = paragraphs.index_lines(doc)
    assert lines == {"Index of things", "Title\t1"} and paragraphs.index_lines(None) == set()
    assert paragraphs.in_index({"style": "Contents 1"}, set())
    assert paragraphs.in_index({"style": "Index Heading"}, set())
    assert paragraphs.in_index({"style": "Body", "text": " Title\t1 "}, lines)
    assert not paragraphs.in_index({"style": "Body", "text": "Title"}, lines)
    assert not paragraphs.in_index({"style": None, "text": 5}, set())


def test_preserved_without_or_with_an_unchanged_initial_document():
    assert paragraphs.preserved(None, document(), {}) == (True, "no_initial_doc_baseline")
    assert paragraphs.preserved(document(*BODY), document(*copy.deepcopy(BODY)), {})[0] is True
    assert paragraphs.preserved({}, document(), {})[0] is True


def test_preserved_notices_a_changed_count_and_any_changed_field():
    before = document(*BODY)
    holds, detail = paragraphs.preserved(before, document(*BODY[:2]), {})
    assert holds is False and detail == {"reason": "paragraph_count_changed", "initial": 3, "final": 2}
    for field, value in (("style", "Other"), ("outline_level", 1), ("break_type", "PAGE_BEFORE"), ("list_id", "l1"),
                         ("para_adjust", "3"), ("para_bottom_margin_100mm", 10), ("text_if_rejected", "x"),
                         ("plain_text", "x"), ("portions", [portion("First point.", color=9)])):
        after = document(BODY[0], {**BODY[1], field: value}, BODY[2])
        holds, detail = paragraphs.preserved(before, after, {})
        assert holds is False and [d["index"] for d in detail] == [1], field


def test_preserved_allows_declared_fields_on_declared_paragraphs_only():
    before = document(*BODY)
    after = document(BODY[0], para("First point, edited.", portions=[portion("First point, edited.", 14.0)]), BODY[2])
    text_fields = ["plain_text", "text_if_accepted", "text_if_rejected", "text_portions", "char_heights"]
    assert paragraphs.preserved(before, after, {"First point.": text_fields})[0] is True
    assert paragraphs.preserved(before, after, {"First point.": text_fields[:3]})[0] is False
    assert paragraphs.preserved(before, after, {"Second point.": text_fields})[0] is False
    restyled = document(BODY[0], {**after["paragraphs"][1], "style": "Other"}, BODY[2])
    assert paragraphs.preserved(before, restyled, {"First point.": text_fields})[0] is False
    # The declared text may be the paragraph's text with its marks.
    marked = document(BODY[0], {**BODY[1], "text": "First point.1"}, BODY[2])
    assert paragraphs.preserved(marked, after, {"First point.1": text_fields})[0] is True


def test_preserved_reports_the_first_few_differences_and_skips_indexes_on_request():
    before = document(*[para(f"p{i}") for i in range(8)])
    after = document(*[para(f"p{i}", "Other") for i in range(8)])
    assert len(paragraphs.preserved(before, after, {})[1]) == paragraphs.MAX_REPORTED_DIFFERENCES
    index = {"indexes": [{"title": "List", "text": "List\nTitle\t1"}]}
    before = document(*BODY, **index)
    after = document(para("List", "Index Heading"), para("Title\t1"), *BODY, **index)
    assert paragraphs.preserved(before, after, {}, ignore_indexes=True)[0] is True
    assert paragraphs.preserved(before, after, {})[0] is False


def test_preserved_cannot_read_a_paragraph_whose_text_is_not_a_value():
    broken = document({**BODY[0], "text": ["x"]}, *BODY[1:])
    with pytest.raises(TypeError):
        paragraphs.preserved(broken, document(*BODY), {"Title": ["plain_text"]})
    with pytest.raises(ValueError):
        paragraphs.preserved(document({**BODY[0], "outline_level": "one"}), document(BODY[0]), {})


def test_paragraphs_equal_verbatim_or_in_the_declared_tier():
    expected = ["Title", "First point.", "Second point."]
    params = {"expected_paragraphs": expected, "text_tiers": {"First point.": {"tier": "text"}}, "name": "body"}
    assert run("writer.paragraphs_equal", state(document(*BODY)), **params) == [("body", True)]
    loose = document(BODY[0], para("first  point"), BODY[2])
    assert run("writer.paragraphs_equal", state(loose), **params) == [("body", True)]
    assert run("writer.paragraphs_equal", state(loose), **{**params, "text_tiers": {}}) == [("body", False)]
    lower = document(BODY[0], BODY[1], para("second point."))
    assert run("writer.paragraphs_equal", state(lower), **params) == [("body", False)]
    assert run("writer.paragraphs_equal", state(document(*BODY, para(""))), **params) == [("body", False)]
    assert run("writer.paragraphs_equal", state(document(*BODY[:2])), **params) == [("body", False)]
    assert run("writer.paragraphs_equal", state(None), **params) == []
    with pytest.raises(KeyError):
        run("writer.paragraphs_equal", state(document({"plain_text": "Title"})), **params)


FORMAT = {"paragraph": "First point.", "char_height": 14.0, "height_check": "tall", "color": "blue",
          "color_check": "blue"}


def fmt(st, **edit):
    return run("writer.paragraph_format", st, **{**FORMAT, **edit})


def formatted(*portions, text="First point."):
    return state(document(BODY[0], para(text, portions=list(portions)), BODY[2]))


def test_paragraph_format_reads_every_text_portion():
    assert fmt(formatted(portion("First ", 14.0, 0x0000FF), portion("point.", 14.04, 0x3465A4))) == [
        ("tall", True), ("blue", True)]
    assert fmt(formatted(portion("First ", 14.0, 0x0000FF), portion("point.", 14.06, 0))) == [
        ("tall", False), ("blue", False)]
    assert fmt(formatted(portion("First point.", None, None), portion("", 9, 0, kind="Bookmark"))) == [
        ("tall", False), ("blue", False)]
    assert fmt(formatted(portion("", 14.0, 255), portion("x", 14.0, 255, kind="Field"))) == [
        ("tall", False), ("blue", False)]
    assert fmt(formatted(portion("x", 14.0, 255), text="first point")) == [("tall", True), ("blue", True)]


def test_paragraph_format_needs_exactly_one_such_paragraph():
    missing = [("tall", False), ("blue", False)]
    assert fmt(state(document(BODY[0]))) == missing
    twice = document(para("First point.", portions=[portion("x", 14.0, 255)]),
                     para("first point", portions=[portion("x", 14.0, 255)]))
    assert fmt(state(twice)) == missing
    assert fmt(state(None)) == []
    with pytest.raises(KeyError):
        fmt(formatted(portion("x", 14.0, 255)), color="mauve")
    with pytest.raises(ValueError):
        fmt(formatted(portion("x", "tall", 255)))


TEXT = {"containing": "First", "expected_text": "First point.", "absent_text": "Draft", "name": "wording"}


def wording(st):
    return run("writer.paragraph_text", st, **TEXT)


def test_paragraph_text():
    assert wording(state(document(*BODY, body_text="Title\nFirst point."))) == [("wording", True)]
    assert wording(state(document(*BODY))) == [("wording", True)]
    assert wording(state(document(*BODY, body_text="A Draft"))) == [("wording", False)]
    assert wording(state(document(para("First point. More."), BODY[1]))) == [("wording", False)]
    assert wording(state(document(BODY[0], BODY[2]))) == [("wording", False)]
    assert wording(state(None)) == []
    # The body text is only read when the paragraph is right.
    assert wording(state(document(BODY[0], body_text=None))) == [("wording", False)]
    with pytest.raises(TypeError):
        wording(state(document(*BODY, body_text=None)))


def test_paragraphs_preserved_with_an_editable_paragraph_named_by_text_or_by_a_part():
    after = document(BODY[0], para("First point, edited."), BODY[2])
    fields = ["plain_text", "text_if_accepted", "text_if_rejected", "text_portions"]
    by_text = {"name": "others", "editable": [{"text": "First point.", "fields": fields}]}
    by_part = {"name": "others", "editable": [{"containing": "First", "fields": fields}]}
    for params in (by_text, by_part):
        assert run("writer.paragraphs_preserved", state(after, document(*BODY)), **params) == [("others", True)]
        assert run("writer.paragraphs_preserved", state(after), **params) == [("others", True)]
        assert run("writer.paragraphs_preserved", state(None, document(*BODY)), **params) == []
    other = {"name": "others", "editable": [{"containing": "Second", "fields": fields}]}
    assert run("writer.paragraphs_preserved", state(after, document(*BODY)), **other) == [("others", False)]
    nowhere = {"name": "others", "editable": [{"containing": "Absent", "fields": fields}]}
    assert run("writer.paragraphs_preserved", state(after, document(*BODY)), **nowhere) == [("others", False)]
    assert run("writer.paragraphs_preserved", state(document(*BODY), document(*BODY)), **nowhere) == [("others", True)]


def test_paragraphs_preserved_may_leave_indexes_out():
    index = {"indexes": [{"title": "List", "text": "List\nTitle\t1"}]}
    after = document(para("List", "Index Heading"), para("Title\t1"), *BODY, **index)
    before = document(*BODY, **index)
    without = {"name": "others", "editable": [], "ignore_indexes": True}
    assert run("writer.paragraphs_preserved", state(after, before), **without) == [("others", True)]
    assert run("writer.paragraphs_preserved", state(after, before), name="others", editable=[]) == [("others", False)]
