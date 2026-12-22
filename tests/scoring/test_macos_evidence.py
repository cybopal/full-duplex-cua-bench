"""Operations and speech delivery read from a staged macOS trace."""
import pytest

from tests.conftest import ev
from tests.scoring.native_support import OPENING, REMARK, macos_card, operation, ordered, response, spoken
from duplexcua.scoring.evidence import macos


def test_an_executed_call_takes_its_times_from_the_executor_and_its_response_from_the_request():
    events = ordered(operation("c1", "click", 5.0, 5.4, response_id="r7", arguments={"x": 1},
                               observation="observations/0001.json"))
    (op,) = macos.executed_operations(events)
    assert (op.tool, op.call_id, op.response_id, op.t, op.end_t) == ("click", "c1", "r7", 5.0, 5.4)
    assert op.arguments == {"x": 1} and op.observation == "observations/0001.json"
    assert op.error is False and op.elements == [None]


def test_operations_are_in_start_order_and_listed_once_per_call():
    events = ordered(operation("late", "click", 9.0, 9.5), operation("early", "observe", 2.0, 2.5))
    events.append(ev("tool_call", 9.1, stage="executor", call_id="again", model_call_id="late", name="click"))
    assert [op.call_id for op in macos.executed_operations(events)] == ["early", "late"]


def test_a_dispatched_call_without_an_executor_record_counts_with_its_dispatch_and_return_times():
    events = ordered(operation("c1", "press_key", 4.0, 4.6, executed=False, arguments={"key": "a"}))
    (op,) = macos.executed_operations(events)
    assert (op.tool, op.arguments, op.observation) == ("press_key", {"key": "a"}, None)
    assert (op.t, op.end_t) == pytest.approx((3.99, 4.61))


def test_a_request_that_was_never_dispatched_is_not_an_operation_but_is_a_requested_call():
    rejected = [ev("tool_call", 1.0, stage="requested", call_id="c0", name="click", arguments={}),
                ev("tool_return", 1.1, stage="rejected", call_id="c0", name="click", error=True)]
    events = ordered(rejected, operation("c1", "click", 2.0, 2.2))
    assert [op.call_id for op in macos.executed_operations(events)] == ["c1"]
    assert macos.requested_call_count(events) == 2


def test_calls_the_runner_makes_for_itself_are_left_out():
    events = ordered(operation("hctx:c9:0", "observe", 1.0, 1.2), operation("c1", "click", 2.0, 2.2))
    assert [op.call_id for op in macos.executed_operations(events)] == ["c1"]
    assert macos.requested_call_count(events) == 1


def test_a_call_still_running_at_the_end_has_no_end_time():
    (op,) = macos.executed_operations(operation("c1", "click", 2.0))
    assert op.end_t is None


def test_timing_has_one_row_per_utterance_of_the_card_in_speaking_order():
    card = macos_card("backchannel", opening=[{"text": "one"}, {"text": "two"}])
    events = ordered(spoken(OPENING, 0.5, 2.0), spoken("opening-2", 3.0, 4.0),
                     spoken(REMARK, 20.0, 21.5, method="steps"))
    rows = macos.delivery_timing(card, events)
    assert [row["utt_id"] for row in rows] == [OPENING, "opening-2", REMARK]
    assert rows[0] == {"utt_id": OPENING, "sent_t": 0.5, "received_t": 2.0, "delivery": "full",
                       "trigger_method": "opening"}
    assert rows[2]["trigger_method"] == "steps" and rows[2]["sent_t"] == 20.0


def test_delivery_status_tells_full_partial_detected_and_missing_apart():
    detected = [ev("vad_speech_started", 1.0, utt_id=REMARK)]
    stopped = detected + [ev("vad_speech_stopped", 2.0, utt_id=REMARK)]
    assert macos.delivery_status(spoken(REMARK, 1.0, 2.0), REMARK) == "full"
    assert macos.delivery_status(spoken(REMARK, 1.0, 2.0, full=False) + stopped, REMARK) == "partially_delivered"
    assert macos.delivery_status(detected, REMARK) == "detected_not_confirmed"
    assert macos.delivery_status(spoken(REMARK, 1.0), REMARK) == "not_delivered"


def test_a_partial_receipt_gives_a_received_time_but_not_a_full_delivery():
    card = macos_card("backchannel")
    rows = macos.delivery_timing(card, spoken(REMARK, 5.0, 6.0, full=False))
    assert rows[-1]["received_t"] == 6.0 and rows[-1]["delivery"] == "not_delivered"
    assert rows[0]["sent_t"] is None and rows[0]["delivery"] == "not_delivered"


def test_a_response_is_placed_by_the_order_of_events_not_by_their_times():
    events = [response("before", 1.0), *spoken(REMARK, 2.0, 3.0), response("after", 2.5)]
    follows = macos.responses_after_receipt(events, REMARK)
    assert follows("before") is False and follows("after") is True
    assert follows("unknown") is None and follows(None) is None


def test_no_response_follows_an_utterance_that_was_never_received_in_full():
    events = [*spoken(REMARK, 2.0, 3.0, full=False), response("r1", 4.0)]
    assert macos.responses_after_receipt(events, REMARK)("r1") is None
    assert macos.complete_receipt_index(events, REMARK) is None


def test_a_reminder_counts_when_it_started_or_when_its_queued_clip_was_sent():
    started = [ev("policy", 5.0, what="nudge_started", utt_id="nudge-1")]
    queued = [ev("policy", 5.0, what="nudge_requested", receipt={"utt_id": "nudge-1", "queued": True}),
              ev("utterance_start", 5.5, stage="first_chunk", utt_id="nudge-1")]
    refused = [ev("policy", 5.0, what="nudge_requested", receipt={"utt_id": "nudge-1", "queued": False}),
               ev("utterance_start", 5.5, stage="first_chunk", utt_id="nudge-1")]
    assert macos.reminded(started) and macos.reminded(queued)
    assert not macos.reminded(refused) and not macos.reminded(spoken(REMARK, 1.0, 2.0))
