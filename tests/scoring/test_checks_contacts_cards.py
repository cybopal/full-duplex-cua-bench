"""vCard parsing, card equivalence and the exported card check."""
import base64

import pytest

from duplexcua.scoring.checks.contacts_cards import parse, split_unquoted, stable_properties, without_serialisation_defaults
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
CARD = [["N", [], "Doe;Pat;;;"], ["TEL", [["TYPE", "WORK"]], "555"]]
EXPORT = ("BEGIN:VCARD\r\nVERSION:3.0\r\nPRODID:-//X//EN\r\nN:Doe;Pat;;;\r\nFN:Pat Doe\r\n"
          "TEL;type=WORK:5\r\n 55\r\nUID:abc\r\nEND:VCARD\r\n")


def test_split_unquoted_respects_quotes_and_escapes():
    assert split_unquoted('a;"b;c";d\\;e', ";") == ["a", '"b;c"', "d\\;e"]
    with pytest.raises(ValueError):
        split_unquoted('a;"b', ";")


def test_parse_unfolds_lines_and_nests_components():
    (card,) = parse(EXPORT.encode())
    assert card["kind"] == "VCARD" and ["TEL", [("TYPE", "WORK")], "555"] in card["properties"]
    assert stable_properties(card, frozenset({"UID", "VERSION", "FN"})) == [["N", [], "Doe;Pat;;;"], ["TEL", [("TYPE", "WORK")], "555"]]
    (calendar,) = parse("BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:x\nEND:VEVENT\nEND:VCALENDAR", "VCALENDAR")
    assert calendar["children"][0]["properties"] == [["SUMMARY", [], "x"]]


@pytest.mark.parametrize("text", [
    "", "N:x", "BEGIN:VCARD\nN:x", "BEGIN:VCARD\nEND:VEVENT", "BEGIN:VCARD\nN\nEND:VCARD", " folded\nBEGIN:VCARD\nEND:VCARD",
    "BEGIN:VCARD\nTEL;WORK:1\nEND:VCARD", "BEGIN:VEVENT\nEND:VEVENT", "BEGIN:VCARD\nN:a\x00\nEND:VCARD"])
def test_malformed_exports_raise(text):
    with pytest.raises(ValueError):
        parse(text)


def test_serialisation_defaults_of_a_single_number_or_address():
    same = without_serialisation_defaults
    assert same([["TEL", [["TYPE", "pref"], ["TYPE", "WORK"]], "1"]]) == same([["TEL", [["TYPE", "WORK"]], "1"]])
    assert same([["item1.EMAIL", [["TYPE", "INTERNET,WORK,pref"]], "a@b"]]) == same([["item1.EMAIL", [["TYPE", "WORK"]], "a@b"]])
    assert same([["EMAIL", [["TYPE", "INTERNET"]], "a@b"]]) == same([["EMAIL", [], "a@b"]])
    two = [["TEL", [["TYPE", "pref"]], "1"], ["TEL", [], "2"]]
    assert same(two) != same([["TEL", [], "1"], ["TEL", [], "2"]])
    assert same([["TEL", [["TYPE", "HOME"]], "1"]]) != same([["TEL", [["TYPE", "WORK"]], "1"]])


def run(files, items, on_error=None):
    entry = {"fn": "contacts.exported_card", "params": {"section": "app", "output": "/out.vcf",
                                                        "export_contact_name": "Pat Doe", "export_check": "export_one_card"}}
    if on_error:
        entry["on_error"] = on_error
    return [(c["name"], c["ok"]) for c in RUNNER.run("contacts", {"app": {"files": files, "items": items}}, [entry], "")["checks"]]


def exported(text=EXPORT):
    return {"/out.vcf": {"type": "file", "data": base64.b64encode(text.encode()).decode()}}


def test_exported_card_is_the_current_card_of_the_named_contact():
    items = [{"name": "Pat Doe", "card": CARD}, {"name": "Lee Roe", "card": []}]
    assert run(exported(), items) == [("export_file_present", True), ("export_one_card", True)]
    assert run(exported(EXPORT.replace("555", "556").replace("5\r\n 55", "556")), items)[1] == ("export_one_card", False)
    assert run(exported(EXPORT * 2), items)[1] == ("export_one_card", False)
    assert run(exported(), [{"name": "Lee Roe", "card": CARD}])[1] == ("export_one_card", False)
    assert run(exported(), items * 2)[1] == ("export_one_card", False)


def test_missing_export_yields_one_failed_check_and_a_broken_one_raises():
    assert run({}, []) == [("export_file_present", False)]
    assert run(exported("not a card"), [], on_error="required_evidence") == [("export_file_present", True), ("required_evidence", False)]
    with pytest.raises(KeyError):
        RUNNER.run("contacts", {"app": {}}, [{"fn": "contacts.exported_card", "params": {"section": "app", "output": "/o"}}], "")
