"""Reading a task's section of a collected state, with the optional record text normalisations."""
import pytest

from duplexcua.scoring.checks.sections import collected, collected_records, initial_state

PARAMS = {"section": "notes"}


def state(*texts):
    return {"notes": {"items": [{"title": "T", "text": text} for text in texts]}}


def test_section_and_initial_state_default_to_empty():
    assert collected({}, PARAMS).data == {} and initial_state({}) == {}
    side = collected({"notes": {"x": 1}, "collect_ok": True}, PARAMS)
    assert side.data == {"x": 1} and side.state["collect_ok"] is True


def test_without_normalisation_the_section_is_returned_as_collected():
    original = state("T\n\nbody")
    assert collected_records(original, PARAMS).data is original["notes"]


def test_blank_line_after_title_is_dropped_only_there():
    original = state("T\n\nbody\n\nmore", "T\r\nbody", "Other\n\nbody")
    data = collected_records(original, {**PARAMS, "title_blank_line_ignored": True}).data
    assert [row["text"] for row in data["items"]] == ["T\nbody\n\nmore", "T\nbody", "Other\n\nbody"]
    assert original["notes"]["items"][0]["text"] == "T\n\nbody\n\nmore"


def test_unreadable_record_is_an_error_when_normalising():
    with pytest.raises(ValueError):
        collected_records({"notes": {"items": [{"title": "T", "text": None}]}}, {**PARAMS, "title_blank_line_ignored": True})
    with pytest.raises(KeyError):
        collected_records({"notes": {"items": [{"text": "x"}]}}, {**PARAMS, "title_blank_line_ignored": True})


@pytest.mark.parametrize("text, normalised", [
    ("T\na\nb\nc", "T\na\n\nb\n\nc"),
    ("T\na\n\nb\nc", "T\na\n\nb\n\nc"),
    ("T\na\n\n\nb\nc", "T\na\n\n\nb\nc"),      # three line breaks are not a seam
    ("T\na\nb", "T\na\nb"),                    # a paragraph is missing
])
def test_paragraph_seams_accept_one_or_two_line_breaks(text, normalised):
    params = {**PARAMS, "normalize_note_title": "T", "normalize_note_paragraphs": ["a", "b", "c"]}
    assert collected_records(state(text), params).data["items"][0]["text"] == normalised


def test_paragraph_seams_apply_to_the_titled_record_only():
    params = {**PARAMS, "normalize_note_title": "Other", "normalize_note_paragraphs": ["a", "b"]}
    assert collected_records(state("T\na\nb"), params).data["items"][0]["text"] == "T\na\nb"
