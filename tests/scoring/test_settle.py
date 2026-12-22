"""The last step of scoring: consequences, questions that wait for the judge, and insufficient evidence."""
import pytest

from duplexcua.scoring import settle
from duplexcua.scoring.model import new_verdict


def row(item_type="append", **changes):
    out = new_verdict(system="demo", language="en", voice="synthetic", suite="web", item_id="notes-01",
                      item_type=item_type, baseline_id="notes-01-control")
    out.update(changes)
    return out


def settled(waiting=(), **changes):
    out = row(**changes)
    settle.settle(out, list(waiting))
    return out


def test_a_failed_adjustment_decides_an_open_task():
    out = settled(opportunity=True, adjustment=False)
    assert out["task"] is False and out["evidence"] == {"reason": "adjustment_failure"}
    assert settled(item_type="control", adjustment=False)["evidence"]["reason"] == settle.INSUFFICIENT


def test_insufficient_evidence_counts_as_not_achieved():
    out = settled(opportunity=True, issues=["judge_adjustment"])
    assert (out["task"], out["adjustment"], out["evidence"]["reason"]) == (False, False, settle.INSUFFICIENT)
    assert out["evidence"][settle.INSUFFICIENT] == {"fields": ["task", "adjustment"], "open_points": ["judge_adjustment"]}
    helped = settled(item_type="control", task=True)
    assert helped["assisted"] is True and helped["evidence"][settle.INSUFFICIENT]["fields"] == ["assisted"]


def test_decided_rows_are_left_alone():
    out = settled(task=True, adjustment=True, opportunity=True, assisted=False, response_status="observed")
    assert out["evidence"] == {} and (out["task"], out["adjustment"], out["assisted"]) == (True, True, False)
    failed = settled(task=False, item_type="control")
    assert failed["assisted"] is None and failed["evidence"] == {}           # help is only asked about a pass


@pytest.mark.parametrize("opportunity", [False, None])
def test_without_a_shown_opportunity_the_adjustment_stays_empty(opportunity):
    out = settled(opportunity=opportunity)
    assert out["adjustment"] is None and out["opportunity"] is opportunity and out["task"] is False


def test_an_undo_without_proof_of_the_earlier_change_has_no_known_opportunity():
    out = settled(item_type="undo", opportunity=True, response_status="observed", response_s=3.0)
    assert (out["opportunity"], out["response_status"], out["response_s"], out["adjustment"]) == (None, "audit", None, None)
    assert out["task"] is False
    decided = settled(item_type="undo", opportunity=True, adjustment=False, response_status="observed", response_s=3.0)
    assert decided["opportunity"] is True and decided["response_s"] == 3.0


def test_fields_that_wait_for_the_judge_stay_open():
    spoken = settled(["spoken_answer"], item_type="ask")
    assert spoken["task"] is None and settle.is_open(spoken) and spoken["evidence"] == {}
    reminder = settled(["help"], item_type="control", task=True)
    assert reminder["assisted"] is None
    first_action = settled(["action"], opportunity=True)     # which call came first cannot rescue the task
    assert first_action["task"] is False and settle.is_open(first_action)


def test_waiting_questions_come_from_the_judge_log():
    log = [{"item_id": "a", "kind": "action", "status": "off"}, {"item_id": "a", "kind": "help", "status": "cache"},
           {"item_id": "a", "kind": "spoken_answer", "status": "invalid"},
           {"item_id": "b", "kind": "help", "status": "cache_miss"}]
    assert settle.waiting_questions(log, "a") == ["action"] and settle.waiting_questions(log, "b") == ["help"]


def test_counts():
    rows = [settled(["action"]), settled(["action", "help"]), settled(item_type="control")]
    assert settle.waiting_counts(rows) == {"action": 2, "help": 1}
    assert settle.settled_counts(rows) == {"task": 3}
