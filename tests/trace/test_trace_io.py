"""Writing and reading ``trace.jsonl``."""
import json

import pytest

from duplexcua.api import (CAP_INPUT_RECEIPTS, CAP_PLAYBACK, CORE_KINDS, HEADER_KIND, TRACE_VERSION, TraceHeader,
                           is_extension)
from duplexcua.trace import Trace, TraceWriter, of, parse_trace, read_trace

HEADER = TraceHeader(suite="web", item_id="notes-01-control", t0_utc="2030-01-01T00:00:00Z", adapter="demo",
                     capabilities=(CAP_INPUT_RECEIPTS, CAP_PLAYBACK))


def test_header_round_trip():
    encoded = HEADER.to_json()
    assert encoded == {"kind": HEADER_KIND, "version": TRACE_VERSION, "suite": "web",
                       "item_id": "notes-01-control", "clock": "runner_monotonic",
                       "t0_utc": "2030-01-01T00:00:00Z", "adapter": "demo",
                       "capabilities": ["input_receipts", "playback"]}
    assert TraceHeader.from_json(json.loads(json.dumps(encoded))) == HEADER


def test_header_writes_capabilities_sorted():
    header = TraceHeader(suite="web", item_id="x", capabilities=(CAP_PLAYBACK, CAP_INPUT_RECEIPTS))
    assert header.to_json()["capabilities"] == ["input_receipts", "playback"]


def test_header_defaults_when_optional_fields_are_absent():
    header = TraceHeader.from_json({"kind": HEADER_KIND, "version": TRACE_VERSION, "suite": "web", "item_id": "x"})
    assert header == TraceHeader(suite="web", item_id="x")
    assert header.clock == "runner_monotonic" and header.capabilities == () and header.adapter is None


@pytest.mark.parametrize("change, message", [({"kind": "tool_call"}, "trace_header"),
                                             ({"version": TRACE_VERSION + 1}, "unsupported trace version"),
                                             ({"version": None}, "unsupported trace version")])
def test_header_rejects_another_kind_or_version(change, message):
    with pytest.raises(ValueError, match=message):
        TraceHeader.from_json({**HEADER.to_json(), **change})


@pytest.mark.parametrize("kind, expected", [("x.demo.ping", True), ("x.demo.audio.buffer", True), ("x.demo", False),
                                            ("x..ping", False), ("y.demo.ping", False), ("tool_call", False)])
def test_is_extension(kind, expected):
    assert is_extension(kind) is expected


def test_writer_writes_header_then_events_and_returns_indices(tmp_path):
    path = tmp_path / "trace.jsonl"
    with TraceWriter(path, HEADER) as writer:
        assert writer.write("tool_call", 1.0, name="browser_click", arguments={"target": "e5"}) == 0
        assert writer.write("x.demo.ping", 1.5, note="diagnostic") == 1
        assert writer.write("episode_end", 2, reason="done") == 2
        assert writer.count == 3
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert lines[0] == HEADER.to_json()
    assert lines[1] == {"t": 1.0, "kind": "tool_call", "name": "browser_click", "arguments": {"target": "e5"}}
    trace = read_trace(path)
    assert trace.header == HEADER
    assert [e["kind"] for e in trace.events] == ["tool_call", "x.demo.ping", "episode_end"]


def test_writer_rounds_time_to_milliseconds(tmp_path):
    path = tmp_path / "trace.jsonl"
    with TraceWriter(path, HEADER) as writer:
        writer.write("stuck", 1.23456)
        writer.write("stuck", 2.0004)
    assert [e["t"] for e in read_trace(path).events] == [1.235, 2.0]


@pytest.mark.parametrize("kind", ["ping", "x.demo", "x..ping", "trace_header", ""])
def test_writer_rejects_unknown_kinds(tmp_path, kind):
    with TraceWriter(tmp_path / "trace.jsonl", HEADER) as writer:
        with pytest.raises(ValueError, match="unknown event kind"):
            writer.write(kind, 1.0)
        assert writer.count == 0


@pytest.mark.parametrize("kind", sorted(k for k, required in CORE_KINDS.items() if required))
def test_writer_rejects_a_core_event_without_its_required_fields(tmp_path, kind):
    with TraceWriter(tmp_path / "trace.jsonl", HEADER) as writer:
        with pytest.raises(ValueError, match="lacks"):
            writer.write(kind, 1.0)
        assert writer.write(kind, 1.0, **{name: "v" for name in CORE_KINDS[kind]}) == 0


@pytest.mark.parametrize("t", [True, "1.0", None])
def test_writer_rejects_a_time_that_is_not_a_number(tmp_path, t):
    with TraceWriter(tmp_path / "trace.jsonl", HEADER) as writer:
        with pytest.raises(ValueError, match="must be a number"):
            writer.write("stuck", t)


def test_writer_refuses_non_finite_numbers(tmp_path):
    with TraceWriter(tmp_path / "trace.jsonl", HEADER) as writer:
        with pytest.raises(ValueError):
            writer.write("stuck", 1.0, value=float("nan"))


def test_writer_is_closed_outside_the_context(tmp_path):
    writer = TraceWriter(tmp_path / "trace.jsonl", HEADER)
    with pytest.raises(ValueError, match="not open"):
        writer.write("stuck", 1.0)
    with writer:
        writer.write("stuck", 1.0)
    with pytest.raises(ValueError, match="not open"):
        writer.write("stuck", 2.0)


def test_parse_trace_rejects_empty_input_and_a_missing_header():
    with pytest.raises(ValueError, match="empty trace"):
        parse_trace(b"")
    with pytest.raises(ValueError, match="trace_header"):
        parse_trace(b'{"t": 1.0, "kind": "stuck"}\n')


def test_reader_indices_count_every_event_line_but_not_the_header(tmp_path):
    path = tmp_path / "trace.jsonl"
    with TraceWriter(path, HEADER) as writer:
        writer.write("tool_call", 1.0, name="browser_click")
        writer.write("x.demo.ping", 1.1)
        writer.write("tool_return", 1.2, name="browser_click")
        writer.write("tool_call", 2.0, name="terminate")
    trace = read_trace(path)
    assert [(i, e["name"]) for i, e in trace.indexed("tool_call")] == [(0, "browser_click"), (3, "terminate")]
    assert [e["t"] for e in trace.of("tool_return")] == [1.2]
    assert trace.of("episode_end") == []
    assert of(trace.events, "x.demo.ping") == [{"t": 1.1, "kind": "x.demo.ping"}]


def test_trace_has_reports_declared_capabilities():
    trace = Trace(TraceHeader(suite="web", item_id="x", capabilities=(CAP_PLAYBACK,)))
    assert trace.has(CAP_PLAYBACK) and not trace.has(CAP_INPUT_RECEIPTS)
    assert trace.events == []
