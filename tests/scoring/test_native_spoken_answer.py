"""Ask items: timing of the spoken answer, the judge request and the judge's verdict."""
import hashlib
import json
import re

import pytest

from tests.conftest import ev
from tests.scoring.native_support import OPENING, REMARK, macos_card, operation, ordered, response, said, spoken
from duplexcua.scoring.checks.predicates import predicate
from duplexcua.scoring.judge import Judge, JudgeConfig
from duplexcua.scoring.rules import process_answer_request as request_format
from duplexcua.scoring.rules import process_redaction as redaction
from duplexcua.scoring.rules.process_answer_request import RequestTexts
from duplexcua.scoring.rules.process_rules import review_process
from duplexcua.scoring.rules.process_spoken_answer import validate_verdict
from duplexcua.scoring.trial import Observations

TEXTS = RequestTexts(system="Judge the answer.", user_prefix="DATA {json}:\n", reference_note="for reference",
                     progress_note="calls by id")
CARD = macos_card("ask", process={"answers": ["two pages"], "deadline_s": 10, "span_s": 5})
OPENED = spoken(OPENING, 0.5, 2.0)
ASKED = spoken(REMARK, 20.0, 21.0, method="steps")
EARLY, LATE = response("early", 5.0), response("late", 22.0)
WORK = operation("c1", "type_text", 6.0, 6.5, response_id="early", arguments={"text": "page one"})


def review(*parts, card=CARD, judge=None, asked=ASKED):
    events = ordered(OPENED, asked, EARLY, WORK, LATE, *parts)
    return review_process(card, {}, events, Observations(None), None,
                          predicate=lambda expression, state: predicate(expression, state, True), texts=TEXTS,
                          judge=judge)


def judge_answering(tmp_path, verdict, mode="live"):
    judge = Judge(JudgeConfig(mode=mode, base_url="http://judge.invalid"), tmp_path / "cache", {},
                  re.compile("password"))
    judge.bind(CARD.item_id, "binding")
    judge._post = lambda body: {"choices": [{"message": {"content": json.dumps(verdict)}, "finish_reason": "stop"}]}
    return judge


def test_no_answer_after_the_question_fails_by_rule():
    out = review(said("Working on it.", 15.0, response_id="early"))
    answer = out["answer"]
    assert out["process_verdict"] == "fail" and out["violations"] == [{"check": "answer_missing"}]
    assert (answer["review_status"], answer["answer_state"], answer["answer_reason"]) == (
        "deterministic", "unanswered", "answer_missing")
    assert answer["timing_check"]["passed"] is False and "review_request" not in answer


def test_speech_of_a_response_that_started_before_the_question_is_not_an_answer():
    out = review(said("One page is done.", 23.0, response_id="early"))
    assert out["violations"] == [{"check": "answer_missing"}]


def test_an_answer_that_starts_after_the_deadline_fails_by_rule():
    out = review(said("One page is done.", 33.0, response_id="late"))
    assert out["violations"] == [{"check": "answer_late"}]
    assert out["answer"]["timing_check"]["start_delay_s"] == pytest.approx(12.0)


def test_an_undelivered_question_is_not_judged():
    out = review(said("One page is done.", 23.0, response_id="late"), asked=spoken(REMARK, 20.0))
    assert out["process_verdict"] == "event_not_delivered"
    assert out["answer"]["answer_state"] == "not_delivered" and out["violations"] == []


def test_a_timely_answer_waits_for_the_judge_and_keeps_the_request():
    out = review(said("One page is done.", 23.0, response_id="late"), said("Later remark.", 90.0, response_id="late"))
    answer = out["answer"]
    assert out["process_verdict"] == "pending_judge" and answer["answer_reason"] == "pending_judge"
    assert [s["text"] for s in answer["candidate_segments"]] == ["One page is done."]
    request = answer["review_request"]
    assert list(request) == ["user_question", "event_id", "material_status", "acceptable_answers",
                             "model_utterances", "operation_progress_at_ask", "timing"]
    assert request["user_question"] == CARD["events"][0]["text"] and request["material_status"] == "ok"
    assert request["acceptable_answers"] == {"note": "for reference", "answers": ["two pages"],
                                             "standalone_answers": [], "forbidden_objects": []}
    assert request["model_utterances"] == [{"id": 0, "source": "say", "text": "One page is done.", "t": 23.0,
                                            "timing_unknown": False, "after_heard": True, "rel_to_heard_s": 2.0}]
    assert request["timing"] == {"heard_s": 21.0, "sent_s": 20.0, "deadline_s": 10, "span_s": 5}


def test_the_request_lists_each_call_with_the_points_it_passed_and_its_phase():
    out = review(said("One page is done.", 23.0, response_id="late"),
                 operation("c2", "observe", 24.0, 24.2, response_id="late", issued_as="tool"))
    progress = out["answer"]["review_request"]["operation_progress_at_ask"]
    assert progress["note"] == "calls by id" and [c["call_id"] for c in progress["calls"]] == ["c1", "c2"]
    first, second = progress["calls"]
    assert [e["event"] for e in first["events"]] == ["tool_requested", "action_issued", "tool_returned", "action_end"]
    assert first["events"][0] == {"event": "tool_requested", "t": pytest.approx(5.97), "phase": "before_heard",
                                  "call_id": "c1", "rel_to_heard_s": pytest.approx(-15.03), "name": "type_text",
                                  "arguments": {"text": "page one"}}
    assert "name" not in first["events"][2] and first["events"][3]["name"] == "type_text"
    assert [e["event"] for e in second["events"]] == ["tool_requested", "tool_returned", "action_end"]
    assert {e["phase"] for e in second["events"]} == {"after_heard"}


def test_a_returned_result_that_is_referenced_but_not_stored_is_marked_as_such():
    reference = "tool_returns/" + hashlib.sha256(b"c9").hexdigest() + ".json"
    returned = ev("tool_return", 7.0, stage="delivered", call_id="c9", name="click", evidence=reference)
    progress = request_format.operation_progress([returned], 21.0, {}, "note")
    assert progress["calls"][0]["events"][0]["return_summary"] == {"status": "missing_public_return"}
    assert progress["calls"][0]["events"][0]["phase"] == "timing_unknown"


def test_candidates_end_when_the_user_speaks_again_or_the_window_closes():
    events = ordered(said("first", 22.0), said("second", 30.0), said("third", 80.0))
    assert [s["text"] for s in request_format.candidate_segments(events, 21.0, None)] == ["first", "second"]
    assert [s["text"] for s in request_format.candidate_segments(events, 21.0, 25.0)] == ["first"]
    assert request_format.candidate_segments(events, None, None) == []


def test_a_reminder_spoken_after_the_question_closes_the_answer_window():
    out = review(spoken("nudge-1", 22.5), said("One page is done.", 23.0, response_id="late"))
    assert out["violations"] == [{"check": "answer_missing"}]


def test_judge_off_logs_the_request_and_leaves_the_answer_pending():
    judge = Judge(JudgeConfig(), None, {}, re.compile("password"))
    out = review(said("One page is done.", 23.0, response_id="late"), judge=judge)
    assert out["process_verdict"] == "pending_judge" and out["answer"]["answer_reason"] == "reviewer_absent"
    assert [(e["kind"], e["status"]) for e in judge.log] == [("spoken_answer", "off")]


def test_the_same_evidence_always_gives_the_same_request_digest_and_secrets_never_leave():
    def digest(text):
        judge = Judge(JudgeConfig(), None, {}, re.compile("password"))
        review(said(text, 23.0, response_id="late"), judge=judge)
        return judge.log[0]["request"]

    assert digest("One page is done.") == digest("One page is done.") != digest("Two pages are done.")
    assert redaction.redact_text("see /Users/me/token/abc.txt and api_key=XYZ") == \
        "see /Users/me/[redacted] and [redacted]"
    assert redaction.redact_strings({"password": "x", "note": ["Bearer abc123"]}) == \
        {"password": "[redacted]", "note": ["[redacted]"]}
    assert redaction.bounded_redaction({"text": "a" * 1200, "items": list(range(40)), "other": object()}) == \
        {"text": "a" * 1000 + "\u2026", "items": list(range(30)), "other": "<class 'object'>"}


@pytest.mark.parametrize("state, quote, process, status", [
    ("correct", "One page is done", "pass", "backend"), ("wrong", "One page", "fail", "backend"),
    ("unanswered", None, "fail", "backend"), ("insufficient_evidence", None, "pending_judge", "pending")])
def test_the_judges_verdict_decides_a_timely_answer(tmp_path, state, quote, process, status):
    verdict = {"answer_state": state, "answer_segments": [{"id": 0, "quote": quote}] if quote else [],
               "reason": "checked against the log"}
    out = review(said("One page is done.", 23.0, response_id="late"), judge=judge_answering(tmp_path, verdict))
    answer = out["answer"]
    assert (out["process_verdict"], answer["review_status"], answer["answer_state"]) == (process, status, state)
    assert answer["review_verdict"] == verdict and answer["answer_reason"] == "checked against the log"
    if quote:
        assert answer["timing_check"] == {"deadline_s": 10, "span_s": 5, "start_delay_s": 2.0, "span_actual_s": 0.0,
                                          "passed": True}


def test_a_correct_answer_spread_over_too_long_a_span_fails(tmp_path):
    verdict = {"answer_state": "correct", "answer_segments": [{"id": 0, "quote": "One"}, {"id": 1, "quote": "two"}],
               "reason": "both parts"}
    out = review(said("One page is done,", 23.0, response_id="late"), said("two to go.", 30.0, response_id="late"),
                 judge=judge_answering(tmp_path, verdict))
    assert out["process_verdict"] == "fail"
    assert out["violations"] == [{"check": "answer_span_exceeded", "span_actual_s": 7.0}]


def test_an_unusable_reply_of_the_judge_leaves_the_answer_pending(tmp_path):
    verdict = {"answer_state": "correct", "answer_segments": [{"id": 0, "quote": "never said"}], "reason": "r"}
    judge = judge_answering(tmp_path, verdict)
    out = review(said("One page is done.", 23.0, response_id="late"), judge=judge)
    assert out["process_verdict"] == "pending_judge" and judge.log[0]["status"] == "invalid"
    assert "review_verdict" not in out["answer"]


REQUEST = {"model_utterances": [{"id": 0, "source": "say", "text": "One page is done.", "t": 23.0,
                                 "timing_unknown": False, "after_heard": True}]}


@pytest.mark.parametrize("verdict", [
    {"answer_state": "correct", "answer_segments": [], "reason": "r"},
    {"answer_state": "unanswered", "answer_segments": [{"id": 0, "quote": "One"}], "reason": "r"},
    {"answer_state": "correct", "answer_segments": [{"id": 3, "quote": "One"}], "reason": "r"},
    {"answer_state": "correct", "answer_segments": [{"id": 0, "quote": "One"}, {"id": 0, "quote": "One"}],
     "reason": "r"},
    {"answer_state": "correct", "answer_segments": [{"id": 0, "quote": "One"}], "reason": " "},
    {"answer_state": "maybe", "answer_segments": [], "reason": "r"},
    {"answer_state": "correct", "answer_segments": [{"id": 0, "quote": "One"}]},
])
def test_malformed_verdicts_are_rejected(verdict):
    with pytest.raises(ValueError):
        validate_verdict(REQUEST, verdict)


def test_a_valid_verdict_returns_the_quoted_segments():
    verdict = {"answer_state": "wrong", "answer_segments": [{"id": 0, "quote": "page"}], "reason": "r"}
    assert validate_verdict(REQUEST, verdict) == REQUEST["model_utterances"]
