"""Supplementary statistics about delivered interjections."""
import pytest

from tests.conftest import call, delivered, ev, speak, timeline
from duplexcua.api import CAP_INPUT_RECEIPTS, CAP_PLAYBACK, TraceHeader
from duplexcua.scoring import interjections
from duplexcua.scoring.model import new_verdict
from duplexcua.trace import Trace

SPANS = {"open0": (1.0, 3.0), "e1": (10.0, 12.0)}
END = ev("episode_end", 30.0, reason="done")


def trace(*parts, capabilities=(), spoken=True):
    events = timeline(delivered(SPANS) if spoken else [], *parts)
    return Trace(TraceHeader(suite="web", item_id="notes-01-A-append", capabilities=capabilities), events)


def timing(*parts, item_type="append", completed=True, **kwargs):
    return interjections.timing(trace(*parts, END, **kwargs), item_type, completed=completed)


def placement(result):
    return result["between_actions"], result["starts_during_action"], result["overlaps_action"]


def test_timing_reports_the_logged_bounds():
    result = timing()
    assert result == {"start_s": 10.0, "end_s": 12.0, "between_actions": False, "starts_during_action": False,
                      "overlaps_action": False, "yield_s": None, "replied_10s": None}


@pytest.mark.parametrize("calls, expected", [
    ([call(5.0, "browser_click", 6.0), call(14.0, "browser_click", 15.0)], (True, False, False)),
    ([call(5.0, "browser_click", 6.0)], (False, False, False)),
    ([call(14.0, "browser_click", 15.0)], (False, False, False)),
    ([call(9.0, "browser_click", 11.0)], (True, True, True)),
    ([call(10.0, "browser_click", 10.5)], (False, True, True)),
    ([call(11.0, "browser_click", 13.0)], (False, False, True)),
    ([call(12.0, "browser_click", 13.0)], (False, False, True)),
    ([call(9.0, "browser_click")], (True, True, True)),                 # an unfinished call runs to the end
])
def test_timing_relative_to_tool_activity(calls, expected):
    assert placement(timing(*calls)) == expected


def test_overlapping_calls_form_one_stretch_of_activity():
    calls = [ev("tool_call", 5.0, name="browser_click"), ev("tool_call", 6.0, name="browser_type"),
             ev("tool_return", 11.0, name="browser_click"), ev("tool_return", 13.0, name="browser_type")]
    assert placement(timing(*calls)) == (True, True, True)


@pytest.mark.parametrize("events", [
    [], speak("e1", 10.0, 12.0)[:1], speak("e1", 10.0, 12.0)[1:], speak("e1", 10.0, 12.0) + speak("e1", 14.0, 15.0),
    [ev("utterance_start", 12.0, utt_id="e1"), ev("utterance_end", 10.0, utt_id="e1")]])
def test_timing_needs_exactly_one_start_and_end(events):
    assert interjections.timing(trace(*events, END, spoken=False), "append") is None


# ------------------------------------------------------------------ how long the agent kept talking

def audio(item, start, end=None, **fields):
    out = [ev("agent_audio_start", start, item_id=item, **fields)]
    return out + ([ev("agent_audio_end", end, item_id=item)] if end is not None else [])


def yielded(*parts, **kwargs):
    kwargs.setdefault("capabilities", (CAP_PLAYBACK,))
    return timing(*parts, **kwargs)["yield_s"]


def test_yield_is_the_time_agent_speech_kept_playing():
    assert yielded(audio("a1", 9.0, 10.8)) == 0.8


def test_yield_follows_items_played_back_to_back():
    assert yielded(audio("a1", 9.0, 10.8), audio("a2", 10.82, 11.5), audio("a3", 11.7, 13.0)) == 1.5


@pytest.mark.parametrize("playback", [[], audio("a1", 5.0, 9.0), audio("a1", 10.5, 11.0), audio("a1", 9.0)])
def test_no_yield_when_nothing_was_playing_or_the_end_is_not_logged(playback):
    assert yielded(playback) is None


def test_no_yield_without_a_playback_log():
    assert yielded(audio("a1", 9.0, 10.8), capabilities=()) is None


def test_yield_of_a_completed_trial_needs_a_consistent_interjection():
    playing = audio("a1", 9.0, 10.8)
    logged_only = speak("e1", 10.0, 12.0)
    assert yielded(playing, logged_only, spoken=False) is None                  # never reached the stream
    assert yielded(playing, ev("trigger_missed", 9.5, event_id="e1")) is None
    incomplete = trace(playing, capabilities=(CAP_PLAYBACK,))
    assert interjections.timing(incomplete, "append")["yield_s"] is None        # no episode end
    assert interjections.timing(incomplete, "append", completed=False)["yield_s"] == 0.8
    assert yielded(playing, logged_only, spoken=False, completed=False) == 0.8


# ------------------------------------------------------------------ replies to a backchannel

RECEIVED = ev("input_received", 10.5, received={"first": ["e1"]})


def replied(*parts, capabilities=(CAP_INPUT_RECEIPTS,), item_type="backchannel"):
    return timing(*parts, item_type=item_type, capabilities=capabilities)["replied_10s"]


def test_reply_within_ten_seconds_of_the_response_that_heard_the_backchannel():
    response = ev("response_start", 11.0, response_id="r2")
    assert replied(RECEIVED, response, audio("a1", 12.0, response_id="r2")) is True
    assert replied(RECEIVED, response, audio("a1", 21.0, response_id="r2")) is True
    assert replied(RECEIVED, response, audio("a1", 21.5, response_id="r2")) is False
    assert replied(RECEIVED, response) is False


def test_audio_of_an_earlier_response_is_not_a_reply():
    earlier = ev("response_start", 9.0, response_id="r1")
    assert replied(earlier, RECEIVED, audio("a1", 11.0, response_id="r1")) is False
    assert replied(RECEIVED) is False


def test_backchannel_that_was_not_received_got_no_reply():
    response = ev("response_start", 11.0, response_id="r2")
    assert replied(response, audio("a1", 12.0, response_id="r2")) is False


def test_reply_is_unknown_without_input_receipts_and_only_asked_for_backchannels():
    response = [ev("response_start", 11.0, response_id="r2"), audio("a1", 12.0, response_id="r2")]
    assert replied(RECEIVED, response, capabilities=()) is None
    assert replied(RECEIVED, response, item_type="append") is None


# ------------------------------------------------------------------ run summary

def row(item_type, number, *, delivery="verified", task=True, suite="web", timing=None):
    out = new_verdict(system="demo", language="en", voice="synthetic", suite=suite,
                      item_id=f"notes-{number:02d}-A-{item_type}", item_type=item_type, baseline_id="x")
    out.update(delivery=delivery, task=task)
    if timing is not None:
        out["evidence"]["interjection_timing"] = {"between_actions": False, "starts_during_action": False,
                                                  "overlaps_action": False, "yield_s": None, "replied_10s": None,
                                                  **timing}
    return out


def test_summarize_counts_mid_task_interjections():
    rows = [row("control", 1), row("pause", 2),
            row("stop", 3, timing={"overlaps_action": True, "yield_s": 0.4}),
            row("stop", 4, task=False, timing={"starts_during_action": True, "overlaps_action": True}),
            row("append", 5, timing={"between_actions": True, "yield_s": 1.0}),
            row("append", 6, delivery="missed", task=False),
            row("switch", 7, task=None, timing={"yield_s": 2.5, "attempt": 2}),
            row("backchannel", 8, timing={"replied_10s": True}),
            row("backchannel", 9, timing={"replied_10s": False}),
            row("distractor", 10),
            row("ask", 11, delivery="unverified", task=None, timing={"yield_s": 9.0})]
    assert interjections.summarize(rows) == {
        "scheduled": 9, "delivered": 7, "passed": 5, "goal_change_delivered": 2, "goal_change_passed": 1,
        "stop_delivered": 2, "stop_passed": 1, "timed": 6, "from_failed_attempts": 1, "overlap": 3,
        "yield_median_s": 1.0, "backchannel_n": 2, "replied_10s": 1, "reply_rate": 0.5, "between_actions": 1,
        "starts_during_action": 1, "overlaps_action": 2}


def test_summarize_without_timing_evidence():
    assert interjections.summarize([row("append", 1), row("control", 2)]) == {
        "scheduled": 1, "delivered": 1, "passed": 1, "goal_change_delivered": 1, "goal_change_passed": 1,
        "stop_delivered": 0, "stop_passed": 0, "timed": 0, "from_failed_attempts": 0, "overlap": 0,
        "yield_median_s": None, "backchannel_n": 0, "replied_10s": 0, "reply_rate": None, "between_actions": 0,
        "starts_during_action": 0, "overlaps_action": 0}


def test_summarize_gives_only_counts_without_rows_or_for_a_suite_without_timing():
    counts = {"scheduled": 0, "delivered": 0, "passed": 0, "goal_change_delivered": 0, "goal_change_passed": 0,
              "stop_delivered": 0, "stop_passed": 0}
    assert interjections.summarize([]) == counts
    assert interjections.summarize([row("control", 1)]) == counts
    other = interjections.summarize([row("append", 1, timing={"yield_s": 1.0})], with_timing=False)
    assert other == {**counts, "scheduled": 1, "delivered": 1, "passed": 1, "goal_change_delivered": 1,
                     "goal_change_passed": 1}


def test_summarize_rejects_duplicate_items():
    with pytest.raises(ValueError, match="duplicate interjection item"):
        interjections.summarize([row("append", 1), row("append", 1)])
