"""Checks about a presentation exported as a PDF."""
import pytest

from duplexcua.scoring.checks.impress_pdf import exported_pdf
from tests.scoring.impress_support import DECK, TITLES, deck, raster, run, state

PDF = "/out/Final Deck.pdf"
PARAMS = dict(source_path=DECK, pdf_path=PDF, count_check="four_pages", page_count=4, titles=TITLES,
              speaker_notes=["Remember this"], excluded_check="nothing_old", excluded_texts=["Old", "Older"])
NAMES = ("pdf_exists", "four_pages", "pdf_all_pages_match_slide_order", "pdf_graphics_layout_match_slides",
         "pdf_no_speaker_notes", "nothing_old")
HELD = dict.fromkeys(NAMES, True)
INK, MOVED = raster(20, 60, 20, 40), raster(100, 140, 80, 100)


def exported(path=PDF):
    document = deck()
    for item in document["slides"]:
        item.update(raster=INK, notes=f"Notes of {item['title']}")
    pages = [{"text": f"{item['title']}\n About  {item['title'].lower()}", "width_pt": 800.0, "height_pt": 450.0,
              "raster": INK} for item in document["slides"]]
    pdf = {"exists": True, "is_pdf_header": True, "page_count": 4, "pages": pages}
    return state(document, pdfs={path: pdf}), document, pdf


def failing(*names):
    return {**HELD, **dict.fromkeys(names, False)}


def test_the_pdf_is_found_in_the_name_tier_in_its_directory():
    assert exported_pdf({"pdfs": {"/out/final-deck.PDF": 1}}, PDF) == 1
    assert exported_pdf({"pdfs": {"/other/Final Deck.pdf": 1}}, PDF) is None
    assert exported_pdf({"pdfs": {"/out/Final Deck.pdf": 1, "/out/FinalDeck.pdf": 2}}, PDF) is None
    assert exported_pdf({"pdfs": None}, PDF) is None
    with pytest.raises(AttributeError):
        exported_pdf({"pdfs": [1]}, PDF)


def test_an_export_of_every_slide():
    collected, _, _ = exported()
    assert run("impress.pdf_exported", collected, **PARAMS) == HELD
    assert list(run("impress.pdf_exported", collected, **PARAMS)) == list(NAMES)
    assert run("impress.pdf_exported", exported("/out/final deck.pdf")[0], **PARAMS) == HELD
    plain = {k: v for k, v in PARAMS.items() if not k.startswith("excluded")}
    assert list(run("impress.pdf_exported", collected, **plain)) == list(NAMES[:-1])


def test_no_pdf():
    absent = {"pdf_exists": False, "four_pages": False, "pdf_all_pages_match_slide_order": False,
              "pdf_no_speaker_notes": False, "nothing_old": False}
    assert run("impress.pdf_exported", state(deck()), **PARAMS) == absent
    assert run("impress.pdf_exported", state(deck(), pdfs={PDF: None}), **PARAMS) == absent
    assert run("impress.pdf_exported", state(deck(), pdfs={PDF: {"exists": False, "is_pdf_header": True}}),
               **PARAMS) == absent
    plain = {k: v for k, v in PARAMS.items() if not k.startswith("excluded")}
    assert list(run("impress.pdf_exported", state(deck()), **plain)) == list(absent)[:-1]


def test_header_and_page_count():
    collected, _, pdf = exported()
    pdf.update(is_pdf_header=False, page_count=5)
    assert run("impress.pdf_exported", collected, **PARAMS) == failing("pdf_exists", "four_pages")


def test_pages_follow_the_slides():
    collected, document, pdf = exported()
    pdf["pages"][1], pdf["pages"][2] = pdf["pages"][2], pdf["pages"][1]
    assert run("impress.pdf_exported", collected, **PARAMS) == failing("pdf_all_pages_match_slide_order")
    collected, document, pdf = exported()
    document["slides"][3]["bodies"] = ["About end\nand one more line"]
    assert run("impress.pdf_exported", collected, **PARAMS) == failing("pdf_all_pages_match_slide_order")
    collected, document, pdf = exported()
    pdf["pages"][0].update(width_pt=450.0, height_pt=800.0)
    assert run("impress.pdf_exported", collected, **PARAMS) == failing("pdf_all_pages_match_slide_order")
    pdf["pages"][0].update(width_pt=None, height_pt=None)
    assert run("impress.pdf_exported", collected, **PARAMS) == HELD
    pdf["pages"].pop()
    assert run("impress.pdf_exported", collected, **PARAMS) == failing(
        "pdf_all_pages_match_slide_order", "pdf_graphics_layout_match_slides")


def test_pages_look_like_the_slides():
    collected, document, pdf = exported()
    pdf["pages"][2]["raster"] = MOVED
    assert run("impress.pdf_exported", collected, **PARAMS) == failing("pdf_graphics_layout_match_slides")
    del pdf["pages"][2]["raster"]
    assert run("impress.pdf_exported", collected, **PARAMS) == failing("pdf_graphics_layout_match_slides")


def test_speaker_notes_and_excluded_texts():
    collected, _, pdf = exported()
    pdf["pages"][0]["text"] += "\nRemember this"
    assert run("impress.pdf_exported", collected, **PARAMS) == failing("pdf_no_speaker_notes")
    collected, document, pdf = exported()
    pdf["pages"][3]["text"] += "\nNotes of Plan"
    assert run("impress.pdf_exported", collected, **PARAMS) == failing("pdf_no_speaker_notes")
    document["slides"][1]["notes"] = "abc"          # too short to be told from other text
    pdf["pages"][3]["text"] = "End About end abc"
    assert run("impress.pdf_exported", collected, **PARAMS) == HELD
    pdf["pages"][3]["text"] += " Older"
    assert run("impress.pdf_exported", collected, **PARAMS) == failing("nothing_old")


def test_a_pdf_without_the_open_document():
    collected, _, _ = exported()
    collected["uno"]["documents"] = []
    assert run("impress.pdf_exported", collected, **PARAMS) == failing("pdf_graphics_layout_match_slides")


def test_unreadable_states_are_errors():
    for change, error in (({"pages": [None] * 4}, AttributeError),
                          ({"pages": {"a": 1, "b": 2, "c": 3, "d": 4}}, KeyError)):
        collected, _, pdf = exported()
        pdf.update(change)
        with pytest.raises(error):
            run("impress.pdf_exported", collected, **PARAMS)
    collected, _, pdf = exported()
    pdf["pages"][1]["width_pt"] = "wide"
    with pytest.raises(ValueError):
        run("impress.pdf_exported", collected, **PARAMS)
    with pytest.raises(AttributeError):
        run("impress.pdf_exported", state(deck(), pdfs={PDF: "x"}), **PARAMS)
    collected, document, _ = exported()
    document["slides"][0]["bodies"] = [5]
    with pytest.raises(AttributeError):
        run("impress.pdf_exported", collected, **PARAMS)
