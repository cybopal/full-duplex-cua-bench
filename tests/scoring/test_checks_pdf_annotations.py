"""A highlighted and commented sentence."""
import pytest

from duplexcua.scoring.checks import pdf_annotations  # noqa: F401 - registers the checks
from tests.scoring.pdf_support import page, pdf, run, state

PATH = "/d/Minutes.pdf"
SENTENCE = "The vote is on Monday."
NAMES = {"valid": "is_pdf", "annotation_types": "no_other_annotations", "highlight": "green_highlight",
         "comment": "commented", "text": "text_kept", "others": "others_kept"}
PARAMS = {"source_path": PATH, "expected_page_count": 3, "page": 2, "target_sentence": SENTENCE,
          "comment": "Check the day", "highlight_colour": "green", "names": NAMES}
ALL = {name: True for name in NAMES.values()}
LINK = {"subtype": "/Link", "contents": None}


def highlight(selected=SENTENCE, contents="Check the day", green=True, subtype="/Highlight"):
    return {"subtype": subtype, "selected_text": selected, "contents": contents, "is_green": green}


def document(*annotations, text=f"Agenda. {SENTENCE} Other business.", rotation=0, first=None):
    return pdf(first or page("Page one", annotations=[LINK]), page(text, rotation, annotations), page("Page three"))


def checks(final, initial=document(), **params):
    collected = state({PATH: final}, None if initial is None else {PATH: initial})
    return run("pdf.highlighted_sentence", collected, {**PARAMS, **params})


def failing(final, initial=document(), **params):
    return sorted(name for name, ok in checks(final, initial, **params).items() if not ok)


def test_highlighted_and_commented():
    assert checks(document(highlight())) == ALL
    assert list(checks(document(highlight()))) == list(NAMES.values())
    assert checks(document(highlight(subtype="Highlight", selected=" The vote is\non Monday. "))) == ALL
    assert checks(document(highlight(contents="check the day")), initial=None) == ALL
    popup = {"subtype": "Popup", "contents": "Check the day"}
    assert checks(document(highlight(), popup)) == ALL


def test_document_validity():
    assert failing({**document(highlight()), "is_pdf_header": False}) == ["is_pdf"]
    assert failing({**document(highlight()), "page_count": 4}) == ["is_pdf"]
    assert failing(document(highlight()), expected_page_count=2) == ["is_pdf"]


def test_missing_page_fails_the_page_checks_and_skips_the_annotation_types():
    expected = {"is_pdf": False, "green_highlight": False, "commented": False, "text_kept": False, "others_kept": False}
    assert checks(pdf(page("only"))) == expected
    assert checks(None) == expected
    assert checks({"is_pdf_header": True, "page_count": 3}) == {**expected, "is_pdf": True}


def test_highlight():
    assert failing(document(highlight(green=False))) == ["green_highlight"]
    assert failing(document(highlight(green=1))) == ["green_highlight"]
    assert failing(document(highlight(), highlight(selected="Agenda.", contents=None))) == ["green_highlight"]
    assert failing(document(highlight(selected="Agenda."))) == ["commented", "green_highlight"]
    assert failing(document()) == ["commented", "green_highlight"]
    # A second highlight that is the right one does not make the first one right.
    assert failing(document(highlight(green=False), highlight())) == ["green_highlight"]


def test_comment():
    assert failing(document(highlight(contents="Check the day."))) == ["commented"]
    assert failing(document(highlight(contents=None))) == ["commented"]
    assert failing(document(highlight(contents="Check the date"))) == ["commented"]
    # The comment may sit on a highlight of another colour, as long as it selects the sentence.
    assert failing(document(highlight(contents=None), highlight(green=False))) == ["green_highlight"]


def test_other_annotations_on_the_page():
    note = {"subtype": "/Text", "contents": "x"}
    assert failing(document(highlight(), note)) == ["no_other_annotations"]
    assert checks(document(highlight(), note), initial=document(note)) == ALL
    assert failing(document(highlight()), initial=document(note)) == ["no_other_annotations"]
    popup = {"subtype": "/Popup", "contents": "Check the day"}
    assert failing(document(highlight(), popup, popup)) == ["no_other_annotations"]
    assert failing(document(highlight(), {**popup, "contents": "Else"})) == ["no_other_annotations"]
    # A highlight that was there before is not an allowed extra, it counts as a highlight.
    assert failing(document(highlight(), highlight()), initial=document(highlight())) == ["green_highlight"]


def test_page_text():
    assert failing(document(highlight(), text="Agenda.")) == ["text_kept"]
    assert failing(document(highlight(), rotation=90)) == ["text_kept"]
    assert failing(document(highlight(), text=f"{SENTENCE} More.")) == ["text_kept"]
    assert checks(document(highlight(), text=f"{SENTENCE} More."), initial=None) == ALL
    assert checks(document(highlight(), rotation=360)) == ALL


def test_other_pages():
    assert failing(document(highlight(), first=page("Changed", annotations=[LINK]))) == ["others_kept"]
    assert failing(document(highlight(), first=page("Page one", 90, [LINK]))) == ["others_kept"]
    assert failing(document(highlight(), first=page("Page one"))) == ["others_kept"]
    # Other pages are not compared when the page counts differ.
    assert failing(document(highlight()), initial=pdf(page("x"), page(f"Agenda. {SENTENCE} Other business."))) == []


def test_unreadable_records_are_errors():
    with pytest.raises(AttributeError):
        checks("broken")
    with pytest.raises(AttributeError):
        checks(document(highlight()), initial="broken")
    with pytest.raises(AttributeError):
        checks(document("broken"))
    with pytest.raises(ValueError):
        checks(document(highlight(), rotation="left"))
    # The rotation is not read when the sentence is gone.
    assert failing(document(highlight(), text="Agenda.", rotation="left")) == ["text_kept"]
    with pytest.raises(TypeError):
        checks(document(highlight()), initial={"pages": None})
