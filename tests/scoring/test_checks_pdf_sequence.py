"""A PDF put together from the pages of other PDFs."""
import pytest

from duplexcua.scoring.checks import pdf_sequence
from tests.scoring.pdf_support import RUNNER, page, pdf, run, state, texts

MAIN, EXTRA, JOINED, COPY = "/d/Main.pdf", "/d/Extra.pdf", "/d/Joined.pdf", "/d/Joined Copy.pdf"
SOURCES = [{"file": MAIN, "page_count": 3}, {"file": EXTRA, "page_count": 1}]
ORDER = [[0, 1], [1, 1], [0, 2], [0, 3]]
PARAMS = {"path_from": "joined", "joined": JOINED, "page_count": 4, "sources": SOURCES, "order": ORDER,
          "markers": ["Main 1", "Extra 1", "Main 2", "Main 3"],
          "names": {"exists": "joined_exists", "pages": "joined_order"}}
BOTH = {"joined_exists": True, "joined_order": True}
INITIAL = {MAIN: pdf(*texts("Main", 3)), EXTRA: pdf(*texts("Extra", 1))}


def joined(*names, rotation=0):
    return pdf(*(page(f" {name}\n", rotation) for name in names))


GOOD = ("Main 1", "Extra 1", "Main 2", "Main 3")


def checks(document, initial=INITIAL, others=None, **params):
    records = {**(others or {}), **({} if document is None else {JOINED: document})}
    return run("pdf.page_sequence", state(records, initial), {**PARAMS, **params})


def test_pages_in_order():
    assert checks(joined(*GOOD)) == BOTH
    assert checks(joined("Main 1", "Main 2", "Main 3", "Extra 1")) == {**BOTH, "joined_order": False}
    assert checks(joined(*GOOD, rotation=180)) == {**BOTH, "joined_order": False}
    assert checks(joined(*GOOD, rotation=360)) == BOTH
    assert checks(joined("Main 1 and more", *GOOD[1:])) == {**BOTH, "joined_order": False}


def test_first_pages_only():
    assert checks(joined(*GOOD[:2]), page_count=2) == BOTH
    assert checks(joined("Main 1", "Main 2"), page_count=2) == {**BOTH, "joined_order": False}


def test_existence_and_listed_pages():
    assert checks(None) == {"joined_exists": False, "joined_order": False}
    assert checks(joined(*GOOD[:3])) == {"joined_exists": False, "joined_order": False}
    assert checks({**joined(*GOOD), "is_pdf_header": False}) == {"joined_exists": False, "joined_order": True}
    assert checks({"is_pdf_header": True, "page_count": 4}) == {"joined_exists": True, "joined_order": False}
    found = run("pdf.page_sequence", state({"/d/joined.pdf": joined(*GOOD)}, INITIAL), PARAMS)
    assert found == BOTH


def test_sources_are_read_from_the_initial_state_first():
    edited = {MAIN: pdf(*texts("Edited", 3)), EXTRA: pdf(*texts("Extra", 1))}
    assert checks(joined(*GOOD), others=edited) == BOTH
    assert checks(joined(*GOOD), initial={}, others=INITIAL) == BOTH
    assert checks(joined(*GOOD), initial=None, others=INITIAL) == BOTH
    assert pdf_sequence.expected_texts(state({}, INITIAL), SOURCES, ORDER) == list(GOOD)
    assert pdf_sequence.expected_texts(state({}, {MAIN: INITIAL[MAIN]}), SOURCES, ORDER) is None


def test_markers_stand_in_for_unreadable_sources():
    short = {MAIN: pdf(*texts("Main", 2)), EXTRA: INITIAL[EXTRA]}
    assert checks(joined("Main 1 and more", *GOOD[1:]), initial=short) == BOTH
    assert checks(joined("main 1", *GOOD[1:]), initial=short) == {**BOTH, "joined_order": False}
    assert checks(joined(*GOOD, rotation=90), initial={}) == {**BOTH, "joined_order": False}
    without = {key: value for key, value in PARAMS.items() if key != "markers"}
    collected = state({JOINED: joined(*GOOD)}, short)
    assert run("pdf.page_sequence", collected, without) == {**BOTH, "joined_order": False}
    assert run("pdf.page_sequence", state({JOINED: joined(*GOOD)}, INITIAL), without) == BOTH


def test_same_text_as_a_second_document():
    params = {**PARAMS, "path_from": "copy", "copy": COPY, "same_text_as": "joined"}

    def copy_checks(copy, original):
        records = {COPY: copy} if original is None else {COPY: copy, JOINED: original}
        return run("pdf.page_sequence", state(records, INITIAL), params)["joined_order"]
    assert copy_checks(joined(*GOOD), joined(*GOOD)) is True
    assert copy_checks(joined(*GOOD), joined("Main 1", "Main 2", "Main 3", "Extra 1")) is False
    assert copy_checks(joined(*GOOD), joined(*GOOD[:3])) is False
    assert copy_checks(joined(*GOOD), None) is False
    assert copy_checks(joined("Main 1", "Main 2", "Main 3", "Extra 1"), joined(*GOOD)) is False


def test_unreadable_records_are_errors():
    with pytest.raises(AttributeError):
        checks("broken")
    with pytest.raises(AttributeError):
        checks(joined(*GOOD), initial={MAIN: pdf(page("Main 1"), "broken", page("Main 3")), EXTRA: INITIAL[EXTRA]})
    with pytest.raises(ValueError):
        checks(joined(*GOOD, rotation="left"))
    with pytest.raises(AttributeError):
        checks(pdf(page("Main 1", 90), page(5), page("Main 2"), page("Main 3")))
    with pytest.raises(KeyError):
        checks(joined(*GOOD), path_from="missing")


def test_copy_from_the_additional_collection():
    params = {**{k: v for k, v in PARAMS.items() if k != "markers"}, "path_from": "copy", "copy": COPY,
              "same_text_as": "joined", "collected_apart": True}

    def result(copy, main=joined(*GOOD), initial=INITIAL):
        extra = {"collect_ok": True, "pdfs": {} if copy is None else {COPY: copy}}
        entry = {"fn": "pdf.page_sequence", "params": params}
        checks = RUNNER.run("x", state({JOINED: main}, initial, validation_extra=extra), [entry], "")["checks"]
        return [(c["ok"], bool(c.get("evidence_missing"))) for c in checks]
    assert result(joined(*GOOD)) == [(True, False), (True, False)]
    assert result(joined(*GOOD), main=joined(*GOOD[::-1])) == [(True, False), (False, False)]
    assert result(joined(*GOOD[:3])) == [(False, False), (False, False)]
    assert result(None) == [(False, True), (False, True)]
    assert result(joined(*GOOD), initial={MAIN: pdf(*texts("Main", 2))}) == [(True, False), (False, True)]
