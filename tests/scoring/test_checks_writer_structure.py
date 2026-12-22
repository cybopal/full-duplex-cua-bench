"""Headings and the table of contents."""
import pytest

from duplexcua.scoring.checks import writer_structure as structure
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
PATH = "/Users/admin/Desk/Plan.odt"
DOC = {"source_path": PATH, "source_file": "Plan.odt"}
TOC = {"toc_title": "Overview", "toc_levels": 2, "headings": ["Alpha", "Beta"]}
NAMES = ["single_native_toc", "toc_title_and_level", "toc_contains_all_headings_with_pages"]


def para(text, page=1, **extra):
    return {"text": text, "plain_text": text, "style": "Body", "page_number": page, **extra}


def index(text="Overview\nAlpha\t1\nBeta\t2", **extra):
    return {"title": "Overview", "level": 2, "text": text, "para_before": "Lead", **extra}


def document(*indexes, body=None):
    body = [para("Lead"), para("Alpha"), para("Beta", 2)] if body is None else body
    return {"url": "file://" + PATH, "paragraphs": body, "indexes": list(indexes)}


def state(final, initial=None):
    st = {"uno": {"documents": [final] if final else []}}
    if initial is not None:
        st["initial"] = {"uno": {"documents": [initial]}}
    return st


def run(fn, st, **params):
    return [c["ok"] for c in RUNNER.run("x", st, [{"fn": fn, "params": {**DOC, **params}}], "")["checks"]]


def names(fn, st, **params):
    return [c["name"] for c in RUNNER.run("x", st, [{"fn": fn, "params": {**DOC, **params}}], "")["checks"]]


def toc(st, **edit):
    return run("writer.table_of_contents", st, **{**TOC, **edit})


def test_a_heading_is_known_by_level_or_by_style():
    assert structure.is_heading({"outline_level": 2}, 2) and not structure.is_heading({"outline_level": 1}, 2)
    assert structure.is_heading({"style": "Heading 2"}, 2) and structure.is_heading({"style": "Heading_20_2"}, 2)
    assert not structure.is_heading({"style": "Heading 3", "outline_level": None}, 2)
    assert not structure.is_heading(None, 1) and not structure.is_heading({}, 1)
    with pytest.raises(ValueError):
        structure.is_heading({"outline_level": "two"}, 2)


def test_paragraph_is_heading():
    params = {"paragraph": "Alpha", "level": 1, "name": "alpha_heading"}
    made = document(body=[para("Alpha", style="Heading 1")])
    assert names("writer.paragraph_is_heading", state(made), **params) == ["alpha_heading"]
    assert run("writer.paragraph_is_heading", state(made), **params) == [True]
    assert run("writer.paragraph_is_heading", state(document()), **params) == [False]
    near = document(body=[para("Alpha.", outline_level=1)])
    assert run("writer.paragraph_is_heading", state(near), **params) == [False]
    assert run("writer.paragraph_is_heading", state(None), **params) == []


def test_table_of_contents_holds_for_one_index_that_lists_the_headings_with_their_pages():
    assert names("writer.table_of_contents", state(document(index())), **TOC) == NAMES
    assert toc(state(document(index()))) == [True, True, True]
    assert toc(state(document(index()), document(index()))) == [True, True, True]
    assert toc(state(None)) == []


def test_table_of_contents_without_or_with_several_indexes():
    assert toc(state(document())) == [False, False, False]
    assert toc(state(document(index(), index("x")))) == [False, True, True]


def test_title_and_levels():
    assert toc(state(document(index(title="overview"))))[1] is False
    assert toc(state(document(index(level=3))))[1] is False
    assert toc(state(document(index(level=None))))[1] is False
    with pytest.raises(ValueError):
        toc(state(document(index(level="two"))))
    # The level is only read under the right title.
    assert toc(state(document(index(title="Other", level="two"))))[1] is False


@pytest.mark.parametrize("text, holds", [
    ("Overview\nAlpha\t1\nBeta\t2", True),
    ("Overview\n\n  Alpha ... 1  \nBeta 2 ", True),
    ("Overview\nAlpha\t1\nBeta\t3", False),        # not the page the heading is on
    ("Overview\nAlpha\t1\nBeta", False),           # no page
    ("Overview\nAlpha\t1", False),                 # a heading is missing
    ("Overview\nAlpha\t1\nBeta\t2\nGamma\t2", False),   # a line too many
    ("Overview\nAlpha\t1\nAlpha\t1\nBeta\t2", True),    # the same line twice is one line
    ("Overview\nAlpha\t9\nMore Alpha\t1\nBeta\t2", False),
    ("Alpha\t1\nBeta\t2", True),
    ("", False),
])
def test_listed_lines(text, holds):
    assert toc(state(document(index(text))))[2] is holds


def test_an_untitled_index_is_read_with_the_expected_title():
    assert toc(state(document(index(title=None)))) == [True, False, True]
    assert toc(state(document(index("Other\nAlpha\t1\nBeta\t2", title=None))))[2] is False


def test_a_heading_without_a_known_page_is_listed_with_any_page():
    body = [para("Lead"), para("Alpha", None), {"text": "Beta mark", "plain_text": "Beta"}]
    assert toc(state(document(index("Alpha\t7\nBeta\t8"), body=body)))[2] is True
    assert toc(state(document(index("Alpha\t7\nBeta\t8"), body=[])))[2] is True
    with pytest.raises(ValueError):
        toc(state(document(index(), body=[para("Alpha", "one")])))


def test_the_index_must_stay_where_it_was():
    moved = document(index(para_before="Alpha"))
    assert toc(state(moved, document(index())))[2] is False
    assert toc(state(moved, document(index(para_before=None))))[2] is True
    assert toc(state(moved, document()))[2] is True
    assert toc(state(moved))[2] is True


def test_unreadable_index():
    with pytest.raises(AttributeError):
        toc(state(document(index(text=None))))
    with pytest.raises(AttributeError):
        toc(state(document(index(title=5))), toc_title=5)
