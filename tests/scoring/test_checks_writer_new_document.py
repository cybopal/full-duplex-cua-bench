"""A document created during the trial: its body, header and footer."""
import copy

import pytest

from duplexcua.scoring.checks import writer_new_document, writer_page_styles as page_styles
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
GUIDE = "/Users/admin/Desk/Guide.odt"
TITLE = {"guide_path": GUIDE, "title": "Field Notes", "title_style": "Title", "title_check": "title", "page_count": 1}
PAGES = {"guide_path": GUIDE, "header_text": "Field Notes", "header_check": "header", "first_page_footer_text": "1",
         "footer_check": "footer"}
STYLE = {"header_is_on": True, "header_text": "Field Notes", "header_is_shared": True, "first_is_shared": True,
         "footer_is_on": True, "footer_is_shared": True, "footer_text": "1", "footer_has_page_number_field": True,
         "footer_page_number_offset": 0, "footer_page_number_type": 7, "page_style_numbering_type": 4,
         "follow_style": "Standard"}


def new(**edit):
    document = {"url": "", "page_count": 1, "page_styles_by_page": {"1": "Standard"},
                "paragraphs": [{"text": "Field Notes", "style": "Title", "actual_page_style": "Standard"}],
                "page_styles": {"Standard": copy.deepcopy(STYLE)}}
    document.update(edit)
    return document


def styled(**edit):
    return new(page_styles={"Standard": {**STYLE, **edit}})


NO_DOCUMENT = writer_new_document.NO_DOCUMENT


def state(*documents):
    return {"uno": {"documents": [{"url": "file://" + GUIDE}, *documents]}}


def run(fn, st, **params):
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", st, [{"fn": fn, "params": params}], "")["checks"]]


def header_footer(document):
    return [ok for _, ok in run("writer.new_document_header_footer", state(document), **PAGES)]


def test_exactly_one_new_document():
    params = {"guide_path": GUIDE, "name": "created"}
    assert run("writer.new_document", state(new()), **params) == [("created", True)]
    assert run("writer.new_document", state(), **params) == [("created", False)]
    saved = new(url="file:///Users/admin/Desk/Other.odt")
    assert run("writer.new_document", state(new(), saved), **params) == [("created", False)]
    assert run("writer.new_document", {"uno": {"documents": [new()]}}, **params) == [("created", True)]
    with pytest.raises(AttributeError):
        run("writer.new_document", state(None), **params)


def test_title_paragraph_and_page_count():
    assert run("writer.new_document_title", state(new()), **TITLE) == [("title", True), ("no_filler_pages", True)]
    assert run("writer.new_document_title", state(), **TITLE) == [("title", False), ("no_filler_pages", False)]
    loose = new(paragraphs=[{"text": "field notes.", "style": "Title"}], page_count=2)
    assert run("writer.new_document_title", state(loose), **TITLE) == [("title", True), ("no_filler_pages", False)]
    for body in ([{"text": "Field Notes", "style": "Heading"}], [{"text": "Field Note", "style": "Title"}],
                 [{"style": "Title"}],
                 [{"text": "Field Notes", "style": "Title"}, {"text": ""}], []):
        assert run("writer.new_document_title", state(new(paragraphs=body, page_count=None)), **TITLE) == [
            ("title", False), ("no_filler_pages", False)], body
    with pytest.raises(AttributeError):
        run("writer.new_document_title", state(new(paragraphs=[{"text": "Field Notes"}, None])), **TITLE)


def test_the_first_of_several_new_documents_is_read():
    assert run("writer.new_document_title", state(new(), new(paragraphs=[])), **TITLE)[0] == ("title", True)
    assert run("writer.new_document_title", state(new(paragraphs=[]), new()), **TITLE)[0] == ("title", False)


def test_header_and_footer_of_the_first_page_style():
    assert run("writer.new_document_header_footer", state(new()), **PAGES) == [("header", True), ("footer", True)]
    assert run("writer.new_document_header_footer", state(), **PAGES) == [("header", False), ("footer", False)]
    assert header_footer(styled(header_is_on=1)) == [False, True]
    assert header_footer(styled(header_text=" field  notes ")) == [True, True]
    assert header_footer(styled(header_text="Notes")) == [False, True]
    own_first = {"first_is_shared": False, "footer_has_page_number_field_first": True, "footer_text_first": "1"}
    assert header_footer(styled(header_text_first="Other", **own_first)) == [False, True]
    assert header_footer(styled(header_text_first="field notes", **own_first)) == [True, True]
    assert header_footer(styled(header_is_shared=False, header_text_left="Field Notes")) == [True, True]
    assert header_footer(styled(header_is_shared=False, header_text_left="")) == [False, True]


@pytest.mark.parametrize("edit, holds", [
    ({"footer_is_on": False}, False), ({"footer_has_page_number_field": 1}, False),
    ({"footer_page_number_offset": 1}, False), ({"footer_page_number_offset": None}, True),
    ({"page_style_numbering_type": 5}, False), ({"page_style_numbering_type": None}, True),
    ({"footer_page_number_type": 5}, False), ({"footer_page_number_type": 4}, True),
    ({"footer_page_number_type": None}, True),
    ({"footer_text": "2"}, False), ({"footer_text": " 1 "}, True), ({"footer_text": None}, False),
    ({"first_is_shared": False, "header_text_first": "Field Notes"}, False),
    ({"first_is_shared": False, "header_text_first": "Field Notes", "footer_has_page_number_field_first": True}, False),
    ({"first_is_shared": False, "header_text_first": "Field Notes", "footer_has_page_number_field_first": True,
      "footer_text_first": "1"}, True),
    ({"footer_is_shared": False}, False),
    ({"footer_is_shared": False, "footer_has_page_number_field_left": True}, True),
])
def test_footer(edit, holds):
    assert header_footer(styled(**edit)) == [True, holds]


def test_every_style_that_follows_the_first_page_is_read():
    second = {**STYLE, "follow_style": "Second"}
    chain = new(page_styles={"Standard": {**STYLE, "follow_style": "Second"}, "Second": second})
    assert header_footer(chain) == [True, True]
    chain["page_styles"]["Second"] = {**second, "header_text": "Other", "footer_is_on": False}
    assert header_footer(chain) == [False, False]
    chain["page_styles"]["Standard"]["follow_style"] = "Missing"
    assert header_footer(chain) == [False, False]


def test_which_style_page_one_uses():
    body = [{"actual_page_style": "B"}]
    assert page_styles.first_page_style({"page_styles_by_page": {"1": "A"}, "paragraphs": body}) == "A"
    assert page_styles.first_page_style({"paragraphs": body}) == "B"
    assert page_styles.first_page_style({"paragraphs": [{}]}) == page_styles.DEFAULT_PAGE_STYLE
    assert page_styles.first_page_style({}) == page_styles.DEFAULT_PAGE_STYLE
    other = new(page_styles_by_page={"1": "Cover"})
    assert header_footer(other) == [False, False]
    other["page_styles"]["Cover"] = {**STYLE, "follow_style": ""}
    assert header_footer(other) == [True, True]


def test_style_chain_stops_at_a_repeat_an_end_or_its_limit():
    styles = {f"s{i}": {"follow_style": f"s{i + 1}"} for i in range(9)}
    assert page_styles.style_chain(styles, "s0") == ["s0", "s1", "s2", "s3", "s4"]
    assert page_styles.style_chain({"a": {"follow_style": "b"}, "b": {"follow_style": "a"}}, "a") == ["a", "b"]
    assert page_styles.style_chain({"a": None}, "a") == ["a"] and page_styles.style_chain({}, "") == []


def test_unreadable_styles():
    with pytest.raises(AttributeError):
        header_footer(styled(header_text=None))
    with pytest.raises(AttributeError):
        header_footer(styled(footer_text=1))
    with pytest.raises(TypeError):
        header_footer(styled(follow_style=["x"]))


def test_without_a_new_document_the_detail_says_so():
    result = RUNNER.run("x", state(), [{"fn": "writer.new_document_title", "params": TITLE}], "")
    assert {c["detail"] for c in result["checks"]} == {NO_DOCUMENT}
