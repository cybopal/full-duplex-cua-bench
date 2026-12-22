"""Saved plain text documents of an editor."""
import base64
import hashlib

import pytest

from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
SOURCE, OUTPUT, OTHER = "/w/source.txt", "/out/result.txt", "/w/other.txt"
SOURCE_TEXT, EXPECTED = "Head\nkeep one\nkeep two", "Head\nkeep one"


def entry(text):
    raw = text.encode()
    return {"type": "file", "sha256": hashlib.sha256(raw).hexdigest(), "data": base64.b64encode(raw).decode(), "ino": 1}


def document(path, text, live=None):
    return {"path": path, "disk": text, "live": text if live is None else live}


def section(files, documents):
    return {"files": {path: entry(text) for path, text in files.items()}, "documents": documents}


INITIAL = section({SOURCE: SOURCE_TEXT, OTHER: "other"}, [document(SOURCE, SOURCE_TEXT)])


def run(final, on_error=None, initial=INITIAL, **params):
    spec = {"fn": "documents.saved_text",
            "params": {"section": "app", "source": SOURCE, "source_text": SOURCE_TEXT, "expected_text": EXPECTED,
                       "text_tiers": {}, **params}}
    if on_error:
        spec["on_error"] = on_error
    return [(c["name"], c["ok"]) for c in RUNNER.run("x", {"app": final, "initial": {"app": initial}}, [spec], "")["checks"]]


def test_saved_in_place():
    final = section({SOURCE: EXPECTED + "\n", OTHER: "other"}, [document(SOURCE, EXPECTED + "\n")])
    assert run(final) == [("saved_full_plain_text", True), ("non_target_files", True), ("no_extra_files", True)]


def test_saved_to_the_output_with_the_source_left_alone():
    final = section({SOURCE: SOURCE_TEXT, OTHER: "other", OUTPUT: EXPECTED},
                    [document(OUTPUT, EXPECTED), document(SOURCE, SOURCE_TEXT)])
    assert run(final, output=OUTPUT) == [
        ("saved_full_plain_text", True), ("original_preserved", True), ("non_target_open_document:" + SOURCE, True),
        ("non_target_files", True), ("no_extra_files", True)]


def test_output_required_when_declared_and_source_must_survive():
    in_place = section({SOURCE: EXPECTED, OTHER: "other"}, [document(SOURCE, EXPECTED)])
    assert dict(run(in_place, output=OUTPUT)) == {
        "saved_full_plain_text": False, "original_preserved": False, "non_target_open_document:" + SOURCE: False,
        "non_target_files": False, "no_extra_files": True}


def test_unsaved_edit_does_not_carry_the_text():
    final = section({SOURCE: SOURCE_TEXT, OTHER: "other"}, [document(SOURCE, SOURCE_TEXT, live=EXPECTED)])
    assert dict(run(final)) == {"saved_full_plain_text": False, "original_preserved": True,
                                "non_target_open_document:" + SOURCE: False, "non_target_files": True, "no_extra_files": True}


def test_two_new_copies_are_one_too_many_and_stray_files_are_extra():
    final = section({SOURCE: SOURCE_TEXT, OTHER: "other", "/a.txt": EXPECTED, "/b.txt": EXPECTED},
                    [document("/a.txt", EXPECTED), document("/b.txt", EXPECTED)])
    assert dict(run(final))["saved_full_plain_text"] is False
    final = section({SOURCE: EXPECTED, OTHER: "changed", "/stray": "x"}, [document(SOURCE, EXPECTED)])
    assert dict(run(final)) == {"saved_full_plain_text": True, "non_target_files": False, "no_extra_files": False}


def test_document_opened_for_reading_must_show_its_initial_file():
    final = section({SOURCE: EXPECTED, OTHER: "other"}, [document(SOURCE, EXPECTED), document(OTHER, "other")])
    assert dict(run(final))["non_target_open_document:" + OTHER] is True
    final["documents"][1]["live"] = "typed over"
    assert dict(run(final))["non_target_open_document:" + OTHER] is False


def test_new_lines_may_match_within_their_tier_but_old_lines_may_not():
    tiers = {"Add the new line.": {"tier": "text"}, "keep one": {"tier": "text"}}
    expected = "Head\nkeep one\nAdd the new line."
    final = section({SOURCE: "Head\nkeep one\nadd the new line", OTHER: "other"}, [document(SOURCE, "Head\nkeep one\nadd the new line")])
    assert run(final, expected_text=expected, text_tiers=tiers)[0] == ("saved_full_plain_text", True)
    assert run(final, expected_text=expected)[0] == ("saved_full_plain_text", False)
    final = section({SOURCE: "Head\nKeep one\nAdd the new line.", OTHER: "other"}, [document(SOURCE, "Head\nKeep one\nAdd the new line.")])
    assert run(final, expected_text=expected, text_tiers=tiers)[0] == ("saved_full_plain_text", False)


def test_unreadable_state_raises_in_order():
    final = section({SOURCE: EXPECTED, OTHER: "other"}, [document(SOURCE, EXPECTED), {"path": None, "live": "x", "disk": "x"}])
    assert run(final, on_error="required_evidence") == [("saved_full_plain_text", True), ("required_evidence", False)]
    with pytest.raises(KeyError):
        run({"documents": []})
    rich = section({SOURCE: "{\\rtf1}", OTHER: "other"}, [document(SOURCE, EXPECTED)])
    rich["documents"][0]["disk"] = EXPECTED
    with pytest.raises(ValueError):
        run(rich)


def conditions(initial, *names, **params):
    spec = {"fn": "evidence.conditions",
            "params": {"section": "app", "checks": [{"name": "initial_valid", "condition": "initial_valid"}],
                       "initial_conditions": list(names), "source": SOURCE, "source_text": SOURCE_TEXT + "\n", **params}}
    return RUNNER.run("x", {"app": {}, "initial": {"app": initial}}, [spec], "")["checks"][0]["ok"]


def test_initial_document_conditions():
    assert conditions(INITIAL, "source_document_open", "documents_saved")
    assert not conditions(section({SOURCE: SOURCE_TEXT}, []), "source_document_open")
    assert not conditions(section({SOURCE: SOURCE_TEXT}, []), "documents_saved")
    assert not conditions(section({SOURCE: SOURCE_TEXT}, [document(SOURCE, SOURCE_TEXT)] * 2), "source_document_open")
    unsaved = section({SOURCE: SOURCE_TEXT}, [document(SOURCE, SOURCE_TEXT, live="typed")])
    assert not conditions(unsaved, "source_document_open") and not conditions(unsaved, "documents_saved")
    assert not conditions(section({}, [document(SOURCE, SOURCE_TEXT)]), "documents_saved")
