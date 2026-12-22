"""Files next to the PDFs are preserved."""
import pytest

from duplexcua.scoring.checks import pdf_preserved

from tests.scoring.pdf_support import run


def preserved(collected, hashes, **params):
    return run("pdf.files_preserved", collected, {"preserved_hashes": hashes, **params})


def test_digest_is_read_from_the_extra_files_first_then_from_the_pdf_records():
    collected = {"extra_files": {"/d/a.pdf": {"sha256": "1"}, "/d/c.pdf": "broken"},
                 "pdfs": {"/d/a.pdf": {"sha256": "other"}, "/d/b.pdf": {"sha256": "2"}, "/d/c.pdf": {"sha256": "3"}}}
    assert preserved(collected, {"/d/a.pdf": "1", "/d/b.pdf": "2", "/d/c.pdf": "3", "/d/gone.pdf": "4"}) == {
        "preserved:a.pdf": True, "preserved:b.pdf": True, "preserved:c.pdf": True, "preserved:gone.pdf": False}
    assert preserved(collected, {"/d/a.pdf": "other", "/d/b.pdf": "x"}) == {
        "preserved:a.pdf": False, "preserved:b.pdf": False}
    assert preserved({}, {"/d/a.pdf": "1"}) == {"preserved:a.pdf": False}
    assert preserved({"pdfs": {"/d/a.pdf": "broken"}}, {"/d/a.pdf": "1"}) == {"preserved:a.pdf": False}


def desktop(now, before, **params):
    collected = {"desktop_files": now, "initial": {"desktop_files": before}}
    return preserved(collected, {}, **params).get("no_extra_desktop_files")


def test_desktop_check_needs_both_listings():
    assert preserved({"desktop_files": ["a"]}, {}) == {}
    assert preserved({"desktop_files": ["a"], "initial": {}}, {}) == {}
    assert preserved({"desktop_files": "a", "initial": {"desktop_files": ["a"]}}, {}) == {}
    assert preserved({"initial": {"desktop_files": ["a"]}}, {}) == {}
    assert desktop(["a"], ["a"]) is True


def test_new_desktop_files():
    assert desktop(["a", "b"], ["a"]) is False and desktop([], ["a"]) is True
    assert desktop(["a", "Report.pdf"], ["a"], new_desktop_files=["Report.pdf"]) is True
    assert desktop(["a", "report.pdf"], ["a"], new_desktop_files=["Report.pdf"]) is True
    assert desktop(["a", "Report.pdf", "b"], ["a"], new_desktop_files=["Report.pdf"]) is False
    assert desktop(["a", "Report.txt"], ["a"], new_desktop_files=["Report.pdf"]) is False
    assert desktop(["a"], ["a"], new_desktop_files=["Report.pdf"]) is True
    # Two new files that both carry the wanted name: neither is the expected one.
    assert desktop(["Report.pdf", "report.pdf"], [], new_desktop_files=["Report.pdf"]) is False
    assert pdf_preserved.unexpected_names(["Report.pdf", "report.pdf", "x"], ["x"], ["Report.pdf"]) == [
        "Report.pdf", "report.pdf"]


def test_unreadable_listings_are_errors():
    with pytest.raises(TypeError):
        desktop(["a", {"name": "b"}], ["a"])
    with pytest.raises(TypeError):
        desktop(["a", "b", 1], ["a"])
    with pytest.raises(TypeError):
        preserved({"pdfs": ["/d/a.pdf"]}, {"/d/a.pdf": "1"})
    assert preserved({"pdfs": ["/d/b.pdf"]}, {"/d/a.pdf": "1"}) == {"preserved:a.pdf": False}
    with pytest.raises(KeyError):
        run("pdf.files_preserved", {}, {})
