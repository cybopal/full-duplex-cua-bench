"""Check that a new note embeds an attachment copied into the vault."""
import pytest

from duplexcua.scoring.checks import notes_embeds  # noqa: F401 - registers the function
from duplexcua.scoring.checks.registry import RegistryRunner

RUNNER = RegistryRunner()
PARAMS = {"note": "Work/Memo.md", "body": "To check", "note_check": "note", "body_check": "body",
          "embed_check": "embed", "copy_check": "copy", "resolved_check": "resolved", "picture": "p",
          "attachment": {"digest": "picture", "extension": "gif", "excluded_prefix": "Fixed/"}}


def run(text, pictures=("map.gif",), note="Work/Memo.md", initial=None, **params):
    vault = {name: {"sha256": "p"} for name in pictures}
    if note:
        vault[note] = {"text": text}
    state = {"vault_files": vault, "initial": {"vault_files": initial or {}}}
    entry = {"fn": "notes.attachment_embedded", "params": {**PARAMS, **params}}
    return "".join("+" if c["ok"] else "-" for c in RUNNER.run("x", state, [entry], "")["checks"])


def test_check_names_come_from_the_parameters():
    entry = {"fn": "notes.attachment_embedded", "params": PARAMS}
    names = [c["name"] for c in RUNNER.run("x", {}, [entry], "")["checks"]]
    assert names == ["note", "body", "embed", "copy", "resolved"]


def test_body_then_embed():
    assert run("To check\n\n![[map.gif]]\n") == "+++++"
    assert run("to  check ![[map.gif|200]]") == "+++++"
    assert run("To check\n![](map.gif)", pictures=("Work/map.gif",)) == "+++++"
    assert run("To check\n![a](<../My%20Map.GIF> \"t\")", pictures=("My Map.GIF",)) == "+++++"


def test_the_body():
    assert run("To check.\n![[map.gif]]") == "+-+++"
    assert run("To check this\n![[map.gif]]") == "+-+++"
    assert run("`To check`\n![[map.gif]]") == "+-++-"
    assert run("![[map.gif]]\nTo check") == "++++-"
    assert run("![[map.gif]]") == "+-++-"


def test_the_embed():
    assert run("To check `![[map.gif]]`") == "++-+-"
    assert run("To check ![[map.gif]] ![[map.gif]]") == "++-++"
    assert run("To check ![[map.png]]") == "++-+-"
    assert run("To check ![[other.gif]]") == "++++-"


def test_wiki_targets():
    assert run("To check ![[Maps/map.gif]]", pictures=("Maps/map.gif",)) == "+++++"
    assert run("To check ![[./map.gif]]", pictures=("Work/map.gif",)) == "+++++"
    assert run("To check ![[./map.gif]]", pictures=("map.gif",)) == "++++-"
    assert run("To check ![[Other/map.gif]]", pictures=("Maps/map.gif",)) == "++++-"
    assert run("To check ![[map.gif#top]]", pictures=("Maps/map.gif",)) == "+++++"


def test_the_copy():
    assert run("To check ![[map.gif]]", pictures=()) == "+++--"
    assert run("To check ![[map.gif]]", pictures=("Fixed/map.gif",)) == "+++--"
    assert run("To check ![[map.gif]]", pictures=("map.gif", "Work/map.gif")) == "+++-+"
    assert run("To check ![[map.gif]]", picture="q") == "+++--"


def test_the_note_under_another_spelling_of_its_name():
    assert run("To check ![[map.gif]]", note="Work/memo.md") == "+++++"
    assert run("To check ![[map.gif]]", note="Work/memo.md", initial={"Work/memo.md": {}}) == "---+-"
    assert run("To check ![[map.gif]]", note="memo.md") == "---+-"
    assert run("", note=None) == "---+-" and run("  \n") == "---+-"


def test_an_attachment_without_an_entry_is_an_error():
    state = {"vault_files": {"map.gif": None}}
    with pytest.raises(AttributeError):
        RUNNER.run("x", state, [{"fn": "notes.attachment_embedded", "params": PARAMS}], "")
