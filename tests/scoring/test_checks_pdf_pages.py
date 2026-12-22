"""Rotated pages and a run of pages saved as a new PDF."""
import pytest

from duplexcua.scoring.checks import pdf_pages  # noqa: F401 - registers the checks
from tests.scoring.pdf_support import page, pdf, run, state, texts

SOURCE, EXCERPT = "/d/Manual.pdf", "/d/Part.pdf"
ROTATIONS = {"source_path": SOURCE, "expected_source_pages": 4, "rotations": [0, 0, 270, 0],
             "names": {"page_count": "four_pages", "rotations": "third_page_turned"}}
EXTRACT = {"source_path": SOURCE, "excerpt_path": EXCERPT, "first_page": 3, "rotations": [270, 0],
           "names": {"exists": "part_exists", "rotations": "part_turned", "content": "part_content"}}


def manual(rotation=270, **changes):
    pages = texts("Manual page", 4)
    pages[2] = page("Manual page 3\n", rotation)
    for index, changed in changes.items():
        pages[int(index[1:]) - 1] = changed
    return pdf(*pages)


def rotations(final, initial=manual(0), **params):
    collected = state({SOURCE: final}, None if initial is None else {SOURCE: initial})
    return run("pdf.page_rotations", collected, {**ROTATIONS, **params})


def test_rotated_page():
    assert rotations(manual()) == {"four_pages": True, "third_page_turned": True}
    assert rotations(manual(-90)) == {"four_pages": True, "third_page_turned": True}
    assert rotations(manual(), initial=None) == {"four_pages": True, "third_page_turned": True}
    assert rotations(manual(90))["third_page_turned"] is False
    assert rotations(manual(p1=page("Manual page 1", 180)))["third_page_turned"] is False
    assert rotations(manual(), rotations=[0, 0, 270])["third_page_turned"] is False


def test_page_count_and_listed_pages():
    assert rotations({**manual(), "page_count": 5}) == {"four_pages": False, "third_page_turned": True}
    assert rotations({"page_count": 4}) == {"four_pages": True, "third_page_turned": False}
    assert rotations(None) == {"four_pages": False, "third_page_turned": False}
    assert rotations(manual(), expected_source_pages="4") == {"four_pages": True, "third_page_turned": True}


def test_text_and_annotations_must_be_the_initial_ones():
    assert rotations(manual(p2=page("Edited")))["third_page_turned"] is False
    assert rotations(manual(p2=page(" Manual  page 2 ")))["third_page_turned"] is True
    note = {"subtype": "/Text", "contents": "x", "color_rgb": [1, 0, 0]}
    assert rotations(manual(p2=page("Manual page 2", annotations=[note])))["third_page_turned"] is False
    assert rotations(manual(p2=page("Manual page 2", annotations=[note])),
                     initial=manual(0, p2=page("Manual page 2", annotations=[dict(note)])))["third_page_turned"] is True
    # An initial record with another number of pages: texts are not compared, annotations pairwise.
    assert rotations(manual(p2=page("Edited")), initial=pdf(page("x")))["third_page_turned"] is True
    assert rotations(manual(p1=page("y", annotations=[note])), initial=pdf(page("x")))["third_page_turned"] is False


def extract(excerpt, final=manual(), initial=manual(0), **params):
    records = {SOURCE: final} if excerpt is None else {SOURCE: final, EXCERPT: excerpt}
    collected = state(records, None if initial is None else {SOURCE: initial})
    return run("pdf.extracted_pages", collected, {**EXTRACT, **params})


def test_extracted_pages():
    good = pdf(page("Manual page 3", 270), page("Manual  page 4"))
    assert extract(good) == {"part_exists": True, "part_turned": True, "part_content": True}
    assert extract(pdf(page("Manual page 3"), page("Manual page 4")))["part_turned"] is False
    assert extract(pdf(page("Manual page 2", 270), page("Manual page 3")))["part_content"] is False
    assert extract(good, first_page=2)["part_content"] is False
    assert extract({**good, "is_pdf_header": None}) == {"part_exists": False, "part_turned": True, "part_content": True}


def test_missing_excerpt_or_source_pages():
    missing = {"part_exists": False, "part_turned": False, "part_content": False}
    assert extract(None) == missing
    assert extract(pdf(page("Manual page 3", 270))) == missing
    good = pdf(page("Manual page 3", 270), page("Manual page 4"))
    assert extract(good, final=pdf(page("x")), initial=None) == {**missing, "part_exists": True}
    assert extract(good, final=None, initial=None) == {**missing, "part_exists": True}


def test_excerpt_is_found_by_name_and_compared_with_the_initial_source():
    good = pdf(page("Manual page 3", 270), page("Manual page 4"))
    collected = state({SOURCE: manual(p4=page("Edited later")), "/d/part.pdf": good}, {SOURCE: manual(0)})
    assert run("pdf.extracted_pages", collected, EXTRACT) == {"part_exists": True, "part_turned": True,
                                                              "part_content": True}
    # Without an initial record that reaches the pages, the current source is the reference.
    assert extract(good, final=manual(p4=page("Edited later")), initial=pdf(page("x")))["part_content"] is False


def test_unreadable_records_are_errors():
    with pytest.raises(AttributeError):
        rotations("broken")
    with pytest.raises(AttributeError):
        rotations(manual(), initial="broken")
    with pytest.raises(TypeError):
        rotations(manual(), initial={"pages": None})
    with pytest.raises(ValueError):
        rotations(manual("left"))
    with pytest.raises(AttributeError):
        extract("broken")
    with pytest.raises(AttributeError):
        extract(pdf(page("Manual page 3", 270), "broken"))


def test_excerpt_from_the_additional_collection():
    source = {SOURCE: manual(0)}
    params = {**EXTRACT, "collected_apart": True}
    excerpt = pdf(page("Manual page 3", 270), page("Manual page 4"))
    good = {"part_exists": True, "part_turned": True, "part_content": True}

    def checks(records, collect_ok=True):
        extra = {"collect_ok": collect_ok, "pdfs": records}
        return run("pdf.extracted_pages", state(source, source, validation_extra=extra), params)
    assert checks({EXCERPT: excerpt}) == good
    assert checks({"/d/part.pdf": excerpt}) == good
    assert checks({EXCERPT: {**excerpt, "page_count": 3}}) == {**good, "part_exists": False}
    failed = dict.fromkeys(good, False)
    assert checks({}) == failed
    assert checks({EXCERPT: excerpt, "/d/part.pdf": excerpt}) == failed
    assert checks({EXCERPT: excerpt}, collect_ok=False) == failed
