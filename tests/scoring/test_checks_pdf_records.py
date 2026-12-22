"""PDF records of a collected state."""
import pytest

from duplexcua.scoring.checks import pdf_records as records

from tests.scoring.pdf_support import page, pdf, state


def test_current_and_initial_records():
    collected = state({"/d/a.pdf": pdf(page("now"))}, {"/d/a.pdf": pdf(page("then"))})
    assert records.current(collected, "/d/a.pdf")["pages"][0]["text"] == "now"
    assert records.initial(collected, "/d/a.pdf")["pages"][0]["text"] == "then"
    assert records.current(collected, "/d/b.pdf") is None and records.initial(collected, "/d/b.pdf") is None
    assert records.current({}, "/d/a.pdf") is None and records.current({"pdfs": None}, "/d/a.pdf") is None
    assert records.initial({"initial": "x"}, "/d/a.pdf") is None
    assert records.initial({"initial": {}}, "/d/a.pdf") is None


def test_created_prefers_the_exact_path():
    collected = state({"/d/Summary.pdf": pdf(page("exact")), "/d/summary.pdf": pdf(page("near"))}, {})
    assert records.created(collected, "/d/Summary.pdf")["pages"][0]["text"] == "exact"


def test_created_accepts_one_new_file_with_a_name_tier_equal_name():
    near = {"/d/weekly summary.pdf": pdf(page("near")), "/d/Other.pdf": pdf()}
    assert records.created(state(near, {}), "/d/Weekly Summary.pdf")["pages"][0]["text"] == "near"
    assert records.created(state(near), "/d/Weekly Summary.pdf")["pages"][0]["text"] == "near"
    # Not a file that was there before, not another folder, not another extension, not two candidates.
    assert records.created(state(near, {"/d/weekly summary.pdf": pdf()}), "/d/Weekly Summary.pdf") is None
    assert records.created(state({"/e/weekly summary.pdf": pdf()}, {}), "/d/Weekly Summary.pdf") is None
    assert records.created(state({"/d/weekly summary.txt": pdf()}, {}), "/d/Weekly Summary.pdf") is None
    two = {"/d/weekly summary.pdf": pdf(), "/d/WeeklySummary.pdf": pdf()}
    assert records.created(state(two, {}), "/d/Weekly Summary.pdf") is None


def test_created_cannot_read_a_malformed_listing():
    with pytest.raises(AttributeError):
        records.created({"pdfs": ["/d/a.pdf"]}, "/d/b.pdf")
    with pytest.raises(AttributeError):
        records.created({"pdfs": {"/d/b.pdf": pdf()}, "initial": [1]}, "/d/a.pdf")


def test_page_text_and_rotation():
    assert records.single_spaced("  a \n b\t") == "a b" and records.single_spaced(None) == ""
    assert records.page_text(page(" a\n\nb ")) == "a b" and records.page_text({"text": None}) == ""
    assert records.rotation(page(rotation=450)) == 90 and records.rotation({}) == 0
    assert records.rotation(page(rotation="270")) == 270
    with pytest.raises(AttributeError):
        records.page_text({"text": 5})
    with pytest.raises(ValueError):
        records.rotation(page(rotation="left"))
    with pytest.raises(TypeError):
        records.rotation(page(rotation=None))


def test_document_predicates():
    two = pdf(page(), page())
    assert records.is_document(two, 2) and not records.is_document(two, 3)
    assert not records.is_document({**two, "is_pdf_header": 1}, 2) and not records.is_document(None, 0)
    assert not records.is_document("x", 2)
    assert records.has_pages(two, 2) and not records.has_pages(two, 1) and not records.has_pages(None, 0)
    assert records.has_pages({"pages": None}, 0) and not records.has_pages([1, 2], 2)
    assert records.declared_page_count(two) == 2 and records.declared_page_count(None) is None
    with pytest.raises(AttributeError):
        records.declared_page_count("x")


def test_original_pages_come_from_the_initial_record_when_it_reaches_them():
    before, now = pdf(page("a"), page("b")), pdf(page("c"))
    assert records.original(before, now, 2) is before and records.original(before, now, 3) is now
    assert records.original(None, now, 1) is now and records.original("x", None, 1) is None
