"""Stored observations of a trial: text files and structured documents."""
import json

from duplexcua.scoring.trial import Observations

DOCUMENT = {"tool": "observe", "arguments": {}, "visible_response": {"content": []},
            "guest_result": {"ok": True, "observation_id": "o1", "elements": [{"id": 1, "role": "AXButton"}]}}


def store(tmp_path):
    folder = tmp_path / "observations"
    folder.mkdir()
    (folder / "0001.json").write_text(json.dumps(DOCUMENT))
    (folder / "0002.json").write_text("[1, 2]")
    (folder / "0003.json").write_text("{broken")
    (folder / "0004.txt").write_text("line one\nline two\n")
    return Observations(tmp_path)


def test_a_structured_observation_is_read_by_its_reference(tmp_path):
    assert store(tmp_path).document("observations/0001.json") == DOCUMENT


def test_unreadable_or_foreign_references_give_none(tmp_path):
    observations = store(tmp_path)
    for name in ("observations/0002.json", "observations/0003.json", "observations/0009.json",
                 "observations/0004.txt", "../observations/0001.json", "observations/a1.json", None, 7):
        assert observations.document(name) is None
    assert Observations(None).document("observations/0001.json") is None


def test_text_references_are_unchanged_by_structured_documents(tmp_path):
    observations = store(tmp_path)
    assert observations.lines("observations/0004.txt") == ["line one", "line two"]
    assert observations.lines("observations/0001.json") is None
    assert not Observations.is_reference("observations/0001.json")
