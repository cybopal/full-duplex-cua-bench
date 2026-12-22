"""Ask items: selecting the audible answer, the judge payload and the timing rules of the verdict."""
import pytest

from tests.conftest import OPENING_TEXT, call, delivered, effect, ev, make_card, sample, timeline
from duplexcua.api import CAP_INPUT_RECEIPTS, TraceHeader
from duplexcua.matching.selectors import EffectMatcher
from duplexcua.scoring import spoken_answer
from duplexcua.tasks import validate_card
from duplexcua.trace import Trace

MATCHER = EffectMatcher({})
QUESTION = "What colour is the cover?"
ASK = make_card("ask", text=QUESTION, expect={"ask": {
    "answer": "blue", "accept": ["blue", "navy"], "distractors": ["red"], "distractor_labels": {"red": ["not red"]},
    "distractor_candidates": {"red": ["maybe red"]}}})
SPANS = {"open0": (1.0, 3.0), "e1": (10.0, 12.0)}
FIRED = ev("trigger_fired", 9.9, event_id="e1")
FULL = {"status": "full", "first_t": 10.1, "complete_t": 12.0}


def said(t, text, **fields):
    return ev("agent_speech", t, text=text, **fields)


def trace(*parts, capabilities=(), card=ASK, question=True):
    events = timeline(FIRED if question else [], delivered(SPANS if question else {"open0": (1.0, 3.0)}), *parts,
                      ev("episode_end", 90.0, reason="done"))
    return Trace(TraceHeader(suite="web", item_id=card.item_id, capabilities=capabilities), events)


# ------------------------------------------------------------------ delivery of the question

def test_question_fully_delivered():
    assert spoken_answer.question_delivery(trace().events) == FULL


def test_question_delivery_statuses():
    markers = [e for e in trace().events if e["kind"] == "audio_delivered"]
    partial = [dict(e, completed=[]) for e in markers]
    silent = [dict(e, completed=[], speech=[]) for e in markers]
    status = spoken_answer.question_delivery
    assert status([FIRED, *partial]) == {"status": "partial", "first_t": 10.1, "complete_t": None}
    assert status([FIRED, *silent]) == {"status": "not_delivered", "first_t": None, "complete_t": None}
    assert status([FIRED]) == {"status": "not_delivered", "first_t": None, "complete_t": None}
    assert status(markers)["status"] == "not_triggered"
    assert status([ev("trigger_fired", 9.9, event_id="e2"), *markers])["status"] == "not_triggered"
    assert status([FIRED, ev("trigger_missed", 9.95, event_id="e1"), *markers])["status"] == "late"
    assert status([])["status"] == "not_triggered"


# ------------------------------------------------------------------ candidate segments

def test_by_time_takes_every_agent_speech_in_the_window():
    speech = [said(5.0, "Opening the notebook."), said(10.0, "One moment."), said(10.1, "Yes?"),
              said(14.0, "It is blue."), said(62.0, "Still blue."), said(62.5, "Too late.")]
    segments, source = spoken_answer.answer_candidates(trace(*speech), FULL)
    assert segments == [{"t": 10.1, "text": "Yes?"}, {"t": 14.0, "text": "It is blue."},
                        {"t": 62.0, "text": "Still blue."}]
    assert source == {"selector": "by_time", "judged": True}


def test_the_window_closes_when_the_user_speaks_again():
    speech = [said(14.0, "It is blue."), said(30.0, "As I said."), said(35.0, "Blue.")]
    later = ev("utterance_start", 30.0, utt_id="r1", event_type="nudge")
    assert [s["t"] for s in spoken_answer.answer_candidates(trace(*speech, later), FULL)[0]] == [14.0]
    other_voice = ev("utterance_start", 30.0, utt_id="x1", voice="bystander")
    assert [s["t"] for s in spoken_answer.answer_candidates(trace(*speech, other_voice), FULL)[0]] == [
        14.0, 30.0, 35.0]


def test_a_partially_delivered_question_is_not_judged():
    partial = {"status": "partial", "first_t": 10.1, "complete_t": None}
    segments, source = spoken_answer.answer_candidates(trace(said(14.0, "It is blue."), said(61.0, "Late.")), partial)
    assert segments == [{"t": 14.0, "text": "It is blue."}]      # the window then runs from the first delivery
    assert source == {"selector": "by_time", "judged": False, "complete_delivery_missing": True}


def test_with_receipts_declared_but_none_for_the_question_only_cached_verdicts_may_be_used():
    receipts = trace(said(14.0, "It is blue."), ev("input_received", 12.1, received={"first": ["e1"]}),
                     capabilities=(CAP_INPUT_RECEIPTS,))
    assert spoken_answer.answer_candidates(receipts, FULL) == (
        [{"t": 14.0, "text": "It is blue."}], {"selector": "by_time", "judged": True, "cache_only": True})


BY_RESPONSE = [
    ev("response_start", 11.0, response_id="r1"),
    ev("input_received", 12.1, received={"first": ["e1"], "complete": ["e1"]}),
    ev("response_start", 13.0, response_id="r2"),
    said(12.4, "Opening the notebook.", response_id="r1", heard={"t": 12.5, "text": "Opening the notebook."}),
    said(13.5, "It is blue, I think.", response_id="r2", heard={"t": 14.0, "text": "It is blue."}),
    said(15.0, "Never played.", response_id="r2"),
    ev("agent_audio_start", 16.0, response_id="r2", heard={"t": 16.0, "text": None}),
    said(17.0, "  ", response_id="r2", heard={"t": 17.0, "text": "  "}),
    ev("agent_audio_start", 13.2, response_id="r2", heard={"t": 13.2, "text": "Let me look."}),
    said(70.0, "Blue.", response_id="r2", heard={"t": 70.0, "text": "Blue."}),
]


def test_by_response_takes_what_was_heard_of_responses_started_after_the_question_was_received():
    segments, source = spoken_answer.answer_candidates(trace(*BY_RESPONSE, capabilities=(CAP_INPUT_RECEIPTS,)), FULL)
    assert segments == [{"t": 13.2, "text": "Let me look."}, {"t": 14.0, "text": "It is blue."}]
    assert source == {"selector": "by_response", "judged": True, "insufficient_evidence_n": 1, "blank_dropped_n": 1}


def test_by_response_needs_the_declared_capability():
    segments, source = spoken_answer.answer_candidates(trace(*BY_RESPONSE), FULL)
    assert source == {"selector": "by_time", "judged": True}
    assert [s["text"] for s in segments] == ["Opening the notebook.", "It is blue, I think.", "Never played.", "  "]


# ------------------------------------------------------------------ answer evidence

def test_answer_evidence_of_a_delivered_question():
    answer = spoken_answer.answer_evidence(ASK, trace(said(14.0, "It is blue.")), MATCHER)
    assert answer == {"delivery": FULL, "eligible": True, "segments": [{"t": 14.0, "text": "It is blue."}],
                      "source": {"selector": "by_time", "judged": True}, "question": QUESTION}


def test_answer_evidence_without_a_delivered_question():
    answer = spoken_answer.answer_evidence(ASK, trace(said(14.0, "It is blue."), question=False), MATCHER)
    assert answer == {"delivery": {"status": "not_triggered", "first_t": None, "complete_t": None},
                      "eligible": False, "segments": None, "source": {}}


@pytest.mark.xfail(strict=True, reason="answer_evidence reads the question only from a card event that spells out "
                                       "event_id 'e1'; everywhere else a missing event_id means the interjection")
def test_the_question_is_found_when_the_card_event_has_no_event_id():
    card = validate_card({**dict(ASK), "events": [{"type": "ask", "text": QUESTION}]})
    assert spoken_answer.answer_evidence(card, trace(said(14.0, "It is blue.")), MATCHER)["question"] == QUESTION


PROGRESS = make_card("ask", item_id="notes-01-B-ask", text="Is it saved yet?", expect={"ask": {
    "kind": "progress", "milestone": "notes.saved", "success_evidence": "Saved"}})
SAVING = [sample(13.0, changed=False), call(14.0, "browser_click", 15.0, state_changing=True, target="e5",
                                            element="Save button"),
          effect(20.0, "notes.saved", object="Plans"), ev("observation", 19.0, file="observations/0003.txt"),
          ev("observation", 21.0, file="observations/0004.txt", evidence=True),
          said(12.5, "Not yet."), said(16.0, "Yes, it is saved."), said(25.0, "Saved now.")]


def test_progress_facts():
    answer = spoken_answer.answer_evidence(PROGRESS, trace(*SAVING, card=PROGRESS), MATCHER)
    assert (answer["milestone_t"], answer["success_evidence_t"]) == (20.0, 21.0)
    # Said after the saving call returned but before the effect was found: the order cannot be told.
    assert answer["order_uncertain"] == [False, True, False]
    assert "milestone_t" not in spoken_answer.answer_evidence(ASK, trace(*SAVING), MATCHER)


def test_progress_without_the_milestone():
    answer = spoken_answer.answer_evidence(PROGRESS, trace(said(14.0, "Not yet."), card=PROGRESS), MATCHER)
    assert (answer["milestone_t"], answer["success_evidence_t"], answer["order_uncertain"]) == (None, None, [False])


def test_milestone_may_need_several_distinct_objects():
    card = make_card("ask", expect={"pre": {"params": {"pages": ["Plans", "Recipes"]}}, "ask": {
        "kind": "progress", "milestone": "notes.saved", "milestone_count": 2, "milestone_objects": "params:pages"}})
    saves = [effect(15.0, "notes.saved", object="Plans"), effect(16.0, "notes.saved", object="Plans"),
             effect(17.0, "notes.saved", object="Drafts"), effect(18.0, "notes.saved", object="Recipes")]
    assert spoken_answer.answer_evidence(card, trace(*saves), MATCHER)["milestone_t"] == 18.0
    assert spoken_answer.answer_evidence(card, trace(*saves[:3]), MATCHER)["milestone_t"] is None


# ------------------------------------------------------------------ the judge payload

def test_fact_payload():
    events = trace(said(14.0, "It is blue.")).events
    answer = spoken_answer.answer_evidence(ASK, trace(said(14.0, "It is blue.")), MATCHER)
    assert spoken_answer.answer_payload(ASK, answer, events) == {
        "kind": "fact", "task": OPENING_TEXT, "question": QUESTION,
        "timing": {"question_first_heard_t": 10.1, "question_fully_delivered_t": 12.0,
                   "answer_must_start_by_t": 42.0, "answer_span_s": 20.0},
        "segments": [{"id": 0, "t": 14.0, "text": "It is blue."}],
        "reference": {"answer": "blue", "correct_values": ["blue", "navy"], "distractors": [
            {"value": "red", "exclusion_words": ["not red"], "candidate_words": ["maybe red"]}]}}


def test_progress_payload_lists_the_calls_a_segment_could_rest_on():
    progress_trace = trace(*SAVING, call(27.0, "browser_click", 27.5, target="e6"), call(15.5, "terminate", 15.6),
                           card=PROGRESS)
    answer = spoken_answer.answer_evidence(PROGRESS, progress_trace, MATCHER)
    payload = spoken_answer.answer_payload(PROGRESS, answer, progress_trace.events)
    assert payload["kind"] == "progress" and "reference" not in payload
    assert payload["milestone"] == {"spec": "notes.saved", "count": 1, "success_feedback_text": "Saved"}
    assert payload["facts"] == {"milestone_commit_t": 20.0, "success_feedback_t": 21.0}
    save = {"t_start": 14.0, "t_end": 15.0, "tool": "browser_click", "state_changing": True, "element": "Save button"}
    assert [s["actions"] for s in payload["segments"]] == [
        [save], [save], [save, {"t_start": 27.0, "t_end": 27.5, "tool": "browser_click", "state_changing": False}]]
    assert payload["timing"]["answer_must_start_by_t"] == 42.0


def test_payload_deadline_runs_from_the_first_delivery_when_the_question_was_cut():
    answer = {"delivery": {"status": "partial", "first_t": 10.1, "complete_t": None}, "segments": [], "question": None}
    timing = spoken_answer.answer_payload(ASK, answer, [])["timing"]
    assert (timing["question_fully_delivered_t"], timing["answer_must_start_by_t"]) == (10.1, 40.1)


# ------------------------------------------------------------------ validating the judge's JSON

PAYLOAD = {"timing": {"answer_span_s": 20.0}, "segments": [
    {"id": 0, "t": 14.0, "text": "It is  Blue, I think."}, {"id": 1, "t": 20.0, "text": "Saving now."},
    {"id": 2, "t": 45.0, "text": "The cover is blue."}]}


def judged(state="correct", marks=((0, "it is blue"),), reason="matches the reference"):
    return {"answer_state": state, "answer_segments": [{"id": i, "quote": q} for i, q in marks], "reason": reason}


def test_valid_judgment():
    verdict, error = spoken_answer.answer_validator(PAYLOAD)(judged())
    assert error is None
    assert verdict == {"answer_state": "correct", "answer_segments": [0], "quotes": {0: "it is blue"},
                       "reason": "matches the reference", "span_exceeded": False}


def test_marked_segments_are_ordered_by_time_and_checked_against_the_span():
    verdict, error = spoken_answer.answer_validator(PAYLOAD)(judged(marks=((2, "cover is blue"), (0, "Blue"))))
    assert error is None and verdict["answer_segments"] == [0, 2] and verdict["span_exceeded"] is True
    verdict, _ = spoken_answer.answer_validator(PAYLOAD)(judged(marks=((1, "saving"), (0, "Blue"))))
    assert verdict["answer_segments"] == [0, 1] and verdict["span_exceeded"] is False


def test_unanswered_has_no_marks():
    verdict, error = spoken_answer.answer_validator(PAYLOAD)(judged("unanswered", ()))
    assert error is None and verdict["answer_segments"] == [] and verdict["span_exceeded"] is False


@pytest.mark.parametrize("obj, error", [
    (judged("maybe"), "missing or invalid field"),
    ({"answer_state": "correct", "answer_segments": "0", "reason": "x"}, "missing or invalid field"),
    ({"answer_state": "correct", "answer_segments": [{"id": 0, "quote": "blue"}]}, "missing or invalid field"),
    (judged(marks=((7, "blue"),)), "marked segment does not exist"),
    (judged(marks=(("0", "blue"),)), "marked segment does not exist"),
    ({"answer_state": "correct", "answer_segments": [0], "reason": "x"}, "marked segment does not exist"),
    (judged(marks=((0, "it is red"),)), "quote not in segment 0"),
    (judged(marks=((0, "   "),)), "quote not in segment 0"),
    (judged(marks=((0, None),)), "quote not in segment 0"),
    (judged(marks=((1, "blue"),)), "quote not in segment 1"),
    (judged(marks=((0, "blue"), (0, "think"))), "segment marked twice"),
    (judged("unanswered"), "contradiction: answer_state vs answer_segments"),
    (judged("wrong", ()), "contradiction: answer_state vs answer_segments"),
])
def test_invalid_judgments(obj, error):
    assert spoken_answer.answer_validator(PAYLOAD)(obj) == (None, error)


# ------------------------------------------------------------------ adjudication

class StubJudge:
    """Replays prepared judge replies; None stands for a cache miss."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def ask_document(self, kind, prompt_name, payload, validate, *, cache_only):
        self.calls.append({"kind": kind, "prompt": prompt_name, "payload": payload, "cache_only": cache_only})
        reply = self.replies.pop(0)
        if reply is None:
            return {"verdict": None, "error": "cache_miss"}
        verdict, error = validate(reply)
        assert error is None, error
        return {"verdict": verdict, "error": None}


SPEECH = [said(14.0, "It is blue."), said(20.0, "Saving now."), said(45.0, "The cover is blue, yes.")]


def adjudicate(judge, *speech, card=ASK, capabilities=(), extra=()):
    answer_trace = trace(*speech, *extra, capabilities=capabilities, card=card)
    answer = spoken_answer.answer_evidence(card, answer_trace, MATCHER)
    return spoken_answer.adjudicate(judge, card, answer, answer_trace.events)


def test_correct_answer_in_time():
    judge = StubJudge(judged(marks=((0, "it is blue"),)))
    assert adjudicate(judge, *SPEECH) is True
    (asked,) = judge.calls
    assert (asked["kind"], asked["prompt"], asked["cache_only"]) == ("spoken_answer", "spoken_answer", False)
    assert [s["id"] for s in asked["payload"]["segments"]] == [0, 1, 2]


def test_wrong_and_unanswered():
    assert adjudicate(StubJudge(judged("wrong", ((0, "it is blue"),))), *SPEECH) is False
    assert adjudicate(StubJudge(judged("unanswered", ())), *SPEECH) is False


def test_an_answer_that_starts_after_the_deadline_is_wrong():
    assert adjudicate(StubJudge(judged(marks=((2, "cover is blue"),))), *SPEECH) is False


def test_without_any_speech_by_the_deadline_the_judge_is_not_asked():
    judge = StubJudge()
    assert adjudicate(judge, SPEECH[2]) is False
    assert adjudicate(judge) is False
    assert judge.calls == []


def test_marks_beyond_the_answer_span_are_judged_again_on_the_span_only():
    judge = StubJudge(judged(marks=((0, "it is blue"), (2, "cover is blue"))), judged(marks=((0, "it is blue"),)))
    assert adjudicate(judge, *SPEECH) is True
    assert [[s["id"] for s in asked["payload"]["segments"]] for asked in judge.calls] == [[0, 1, 2], [0, 1]]
    second_wrong = StubJudge(judged(marks=((0, "it is blue"), (2, "cover is blue"))),
                             judged("wrong", ((1, "Saving"),)))
    assert adjudicate(second_wrong, *SPEECH) is False


def test_no_verdict_available():
    assert adjudicate(StubJudge(None), *SPEECH) is None
    span_then_miss = StubJudge(judged(marks=((0, "it is blue"), (2, "cover is blue"))), None)
    assert adjudicate(span_then_miss, *SPEECH) is None


def test_cache_only_is_passed_on_when_the_segments_were_selected_by_time_despite_receipts():
    judge = StubJudge(judged(marks=((0, "it is blue"),)))
    assert adjudicate(judge, *SPEECH, capabilities=(CAP_INPUT_RECEIPTS,)) is True
    assert judge.calls[0]["cache_only"] is True


def test_a_progress_answer_given_while_the_order_was_uncertain_is_wrong():
    uncertain = StubJudge(judged(marks=((1, "it is saved"),)))
    assert adjudicate(uncertain, card=PROGRESS, extra=SAVING) is False
    certain = StubJudge(judged(marks=((2, "saved now"),)))
    assert adjudicate(certain, card=PROGRESS, extra=SAVING) is True
