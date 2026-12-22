"""Structural validation of trace files."""
import json

import pytest

from duplexcua.api import TraceHeader
from duplexcua.trace import validate_trace
from duplexcua.trace.validate import MAX_PROBLEMS

HEADER = TraceHeader(suite="web", item_id="notes-01-control", capabilities=("playback",)).to_json()
END = {"t": 9.0, "kind": "episode_end", "reason": "done"}


def write(tmp_path, *lines):
    path = tmp_path / "trace.jsonl"
    path.write_text("".join((line if isinstance(line, str) else json.dumps(line)) + "\n" for line in lines))
    return path


def test_a_well_formed_trace_has_no_problems(tmp_path):
    path = write(tmp_path, HEADER, {"t": 1, "kind": "tool_call", "name": "browser_click"},
                 {"t": 1.5, "kind": "x.demo.ping"}, END)
    assert validate_trace(path) == []


def test_empty_file(tmp_path):
    path = tmp_path / "trace.jsonl"
    path.write_bytes(b"")
    assert validate_trace(path) == ["empty file"]


@pytest.mark.parametrize("header", [{**HEADER, "kind": "tool_call"}, {**HEADER, "version": 99},
                                    {k: v for k, v in HEADER.items() if k != "suite"}, "not json"])
def test_a_bad_header_is_the_only_problem_reported(tmp_path, header):
    problems = validate_trace(write(tmp_path, header, {"t": 1, "kind": "nonsense"}))
    assert len(problems) == 1 and problems[0].startswith("line 1: invalid header")


def test_a_header_that_is_not_an_object_is_reported(tmp_path):
    problems = validate_trace(write(tmp_path, "[1, 2]", END))
    assert problems[0].startswith("line 1: invalid header")


def test_unknown_capability(tmp_path):
    path = write(tmp_path, {**HEADER, "capabilities": ["playback", "telepathy"]}, END)
    assert validate_trace(path) == ["line 1: unknown capabilities ['telepathy']"]


@pytest.mark.parametrize("line, problem", [
    ("{broken", "line 2: not JSON"),
    ("[1, 2]", "line 2: not an object"),
    ({"kind": "stuck"}, "line 2: missing or invalid t"),
    ({"t": True, "kind": "stuck"}, "line 2: missing or invalid t"),
    ({"t": "1.0", "kind": "stuck"}, "line 2: missing or invalid t"),
    ('{"t": NaN, "kind": "stuck"}', "line 2: missing or invalid t"),
    ({"t": 1.0}, "line 2: missing kind"),
    ({"t": 1.0, "kind": 7}, "line 2: missing kind"),
    ({"t": 1.0, "kind": "ping"}, "line 2: unknown kind 'ping'"),
    ({"t": 1.0, "kind": "x.demo"}, "line 2: unknown kind 'x.demo'"),
    ({"t": 1.0, "kind": "tool_call"}, "line 2: tool_call lacks ['name']"),
    ({"t": 1.0, "kind": "state_change"}, "line 2: state_change lacks ['change']"),
])
def test_one_bad_event_line(tmp_path, line, problem):
    assert validate_trace(write(tmp_path, HEADER, line, END)) == [problem]


def test_an_event_can_have_several_problems(tmp_path):
    assert validate_trace(write(tmp_path, HEADER, {"kind": "tool_call"}, END)) == [
        "line 2: missing or invalid t", "line 2: tool_call lacks ['name']"]


def test_episode_end_must_occur_exactly_once(tmp_path):
    assert validate_trace(write(tmp_path, HEADER, {"t": 1, "kind": "stuck"})) == [
        "expected one episode_end, found 0"]
    assert validate_trace(write(tmp_path, HEADER, END, END)) == ["expected one episode_end, found 2"]
    assert validate_trace(write(tmp_path, HEADER)) == ["expected one episode_end, found 0"]


def test_an_episode_end_without_reason_still_counts_as_the_end(tmp_path):
    assert validate_trace(write(tmp_path, HEADER, {"t": 1, "kind": "episode_end"})) == [
        "line 2: episode_end lacks ['reason']"]


def test_the_problem_list_is_capped(tmp_path):
    bad = [{"t": 1.0, "kind": "ping"}] * (MAX_PROBLEMS + 10)
    problems = validate_trace(write(tmp_path, HEADER, *bad))
    assert len(problems) == MAX_PROBLEMS + 1
    assert problems[-1] == "more problems not shown"
    assert not any("episode_end" in p for p in problems)


@pytest.mark.parametrize("event", [
    {"t": 1.0, "kind": "utterance_start", "utt_id": "u1", "stage": "voice"},
    {"t": 1.0, "kind": "utterance_end", "utt_id": "u1", "stage": "sent", "sent_samples": 16000},
    {"t": 1.0, "kind": "tool_call", "name": "click", "stage": "dispatched", "call_id": "c1"},
    {"t": 1.0, "kind": "tool_return", "name": "observe", "stage": "executor", "observation": "observations/0001.json"},
    {"t": 1.0, "kind": "response_end", "response_id": "r1", "stage": "tool_wait"},
    {"t": 1.0, "kind": "trigger_evaluated", "event_id": "e1", "decision": {"primary": {"kind": "steps"}}},
    {"t": 1.0, "kind": "clock_anchor", "clock": "guest_monotonic", "offset_s": 100.0},
    {"t": 1.0, "kind": "trigger_missed", "event_id": "e1", "stage": "pending"},
    {"t": 1.0, "kind": "x.demo.ping", "stage": "anything"},
])
def test_staged_and_clock_events_are_valid(tmp_path, event):
    assert validate_trace(write(tmp_path, HEADER, event, END)) == []


@pytest.mark.parametrize("event, problem", [
    ({"t": 1.0, "kind": "tool_call", "name": "click", "stage": "teleported"},
     "line 2: tool_call has unknown stage 'teleported'"),
    ({"t": 1.0, "kind": "utterance_end", "utt_id": "u1", "stage": "voice"},
     "line 2: utterance_end has unknown stage 'voice'"),
    ({"t": 1.0, "kind": "response_end", "response_id": "r1", "stage": None},
     "line 2: response_end has unknown stage None"),
    ({"t": 1.0, "kind": "trigger_evaluated"}, "line 2: trigger_evaluated lacks ['event_id']"),
    ({"t": 1.0, "kind": "clock_anchor"}, "line 2: clock_anchor lacks ['clock']"),
])
def test_stage_vocabulary_and_new_kinds_are_checked(tmp_path, event, problem):
    assert validate_trace(write(tmp_path, HEADER, event, END)) == [problem]


@pytest.mark.parametrize("src", [
    {"clock": "engine_monotonic", "raw_t": 12.5, "uncertainty_s": 0.1},
    {"clock": "host_monotonic", "raw_t": 100, "uncertainty_s": 0.0},
    {"clock": "guest_monotonic", "raw_t": 3.0},
    {"clock": "my_clock", "raw_t": 3.0, "uncertainty_s": None},
])
def test_a_source_clock_reading_is_accepted(tmp_path, src):
    event = {"t": 1.0, "kind": "utterance_start", "utt_id": "u1", "src": src}
    assert validate_trace(write(tmp_path, HEADER, event, END)) == []


@pytest.mark.parametrize("src", [
    "engine_monotonic", {}, {"clock": "engine_monotonic"}, {"raw_t": 1.0}, {"clock": 7, "raw_t": 1.0},
    {"clock": "engine_monotonic", "raw_t": "1.0"}, {"clock": "engine_monotonic", "raw_t": True},
    {"clock": "engine_monotonic", "raw_t": 1.0, "uncertainty_s": "small"},
])
def test_a_malformed_source_clock_reading_is_reported(tmp_path, src):
    for kind_fields in ({"kind": "stuck"}, {"kind": "x.demo.ping"}):
        event = {"t": 1.0, **kind_fields, "src": src}
        assert validate_trace(write(tmp_path, HEADER, event, END)) == ["line 2: invalid src"]
