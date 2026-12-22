"""The delegating realtime session (front voice model + planner) on a scripted socket, and the stream output
strategy that cuts its output into voice runs."""
import asyncio
import base64
import hashlib
import json
import time
from types import SimpleNamespace

import aiohttp
import pytest

from duplexcua.agents import registry
from duplexcua.agents.prompts import load_prompts
from duplexcua.agents.realtime import gpt_live as G
from duplexcua.api import (AudioOut, ClockAnchor, InputTranscript, Notice, Observation, OutputTranscript,
                           ProviderError, ResponseAnnounced, ResponseDone, ResponseStarted, SessionConfig,
                           SessionError, SpeechStarted, SpeechStopped, ToolCallEvent, ToolResult, ToolSpec, text_block)
from duplexcua.runner.events import (AgentSpeech, AgentSpeechPlayed, PlaybackEnded, PlaybackStarted, ResponseBegan,
                                     ResponseEnded, VoiceAudio)
from duplexcua.runner.output.stream import StreamOutput, peak_of

KEY = "sk-test-not-a-real-key"
PROFILE = {"model": "gpt-live-1.1", "planner": "gpt-6-luna"}
CONTEXT = "[Context] You are operating this computer for Jordan Lee, who is signed in to Demo as jordan@example.test."
# sha256 of the two prompts the baseline adapter built from the Web instructions with this context line
PROMPT_DIGESTS = {"en": ("3c7c070e04440732", "d9bfdf5cad2e87bf"), "zh": ("ef54e07c77b09281", "9b212dd2d2db15a4")}
VOICED, SILENT = b"\xb8\x0b", b"\x00\x00"


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv(G.KEY_ENV, KEY)


class Socket:
    """A scripted WebSocket: after ``session.started``, ``frames`` are handed out in order; ``react(event)``
    may add frames when the client sends one."""

    def __init__(self, frames=(), react=None):
        self.queue, self.sent, self.react, self.close_code = asyncio.Queue(), [], react, 1000
        self.frames = list(frames)

    async def send_str(self, data):
        event = json.loads(data)
        self.sent.append(event)
        if event["type"] == "session.start":
            self.queue.put_nowait({"type": "session.started", "session": {**event["session"], "id": "s1"}})
            for frame in self.frames:
                self.queue.put_nowait(frame)
        for frame in (self.react(event) if self.react else ()) or ():
            self.queue.put_nowait(frame)
        if event["type"] == "session.close":
            self.queue.put_nowait({"type": "session.closed", "reason": "close_requested", "usage": {"seconds": 7}})

    async def receive(self):
        frame = await self.queue.get()
        if frame is None:
            return SimpleNamespace(type=aiohttp.WSMsgType.CLOSED, data=None, extra=None)
        return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=frame if isinstance(frame, str) else json.dumps(frame))

    async def close(self):
        return None

    async def ws_connect(self, url, headers=None, max_msg_size=0):
        self.url, self.headers = url, headers
        return self


def config(language="en"):
    prompts = load_prompts("duplexcua.envs.web.prompts", language)
    return SessionConfig(
        instructions=prompts.system_instructions(CONTEXT),
        tools=(ToolSpec("browser_click", "Click", {"$schema": "x", "type": "object",
                                                   "properties": {"target": {"type": "string"}}}),
               prompts.finish_tool_spec()),
        initial_observation=Observation("obs0001", (text_block("PAGE ### Snapshot\n- button [ref=e1]"),)),
        language=language)


def session_on(socket, **profile):
    return G.DelegatingRealtimeSession({**PROFILE, **profile}, http_session=lambda: socket)


def planner(delegation, kind, **fields):
    return {"type": "response.event", "delegation_id": delegation, "event": {"type": kind, **fields}}


def call_item(call_id, name="browser_click", arguments='{"target": "e1"}'):
    return {"item": {"type": "function_call", "call_id": call_id, "name": name, "arguments": arguments}}


async def collect(session, n=None, until=None, times=1):
    """Events of the session until ``n`` were read or ``times`` events of type ``until`` arrived."""
    out = []
    async for event in session.events():
        out.append(event)
        times -= until is not None and isinstance(event, until)
        if (n is not None and len(out) >= n) or not times:
            break
    return out


def audio(sample, seconds=0.1):
    return {"type": "session.output_audio.delta", "delta": base64.b64encode(sample * int(seconds * 24000)).decode()}


# ------------------------------------------------------------------------------------------- profile and prompts
def test_profile_validation_and_warnings():
    registry.validate_profile({"protocol": G.PROTOCOL, **PROFILE})
    assert isinstance(registry.create_session({"protocol": G.PROTOCOL, **PROFILE}), G.DelegatingRealtimeSession)
    for bad in ({"model": "m"}, {**PROFILE, "extra": 1}, {**PROFILE, "endpoint": "https://x/y"},
                {**PROFILE, "transcript_split_rule": "other"}, {**PROFILE, "voice_peak_min": 2},
                {**PROFILE, "auth_format": "Bearer"}):
        with pytest.raises(ValueError):
            G.validate_profile({"protocol": G.PROTOCOL, **bad})
    assert G.DelegatingRealtimeSession(PROFILE).warnings == []
    other = G.DelegatingRealtimeSession({"model": "front-2", "planner": "planner-x", "output_voice": "v",
                                         "endpoint": "wss://voice.example/v1/live"})
    assert len(other.warnings) == 3 and other.prices is None and other.url == "wss://voice.example/v1/live"


@pytest.mark.parametrize("language", ["en", "zh"])
def test_prompts_are_those_of_the_baseline(language):
    prompts = load_prompts("duplexcua.envs.web.prompts", language)
    front, back = G.split_instructions(prompts.system_instructions(CONTEXT), language)
    assert tuple(hashlib.sha256(x.encode()).hexdigest()[:16] for x in (front, back)) == PROMPT_DIGESTS[language]
    assert back.startswith(CONTEXT + "\n") and "finish_task" in back and CONTEXT not in front
    assert G.split_instructions("Be brief.", language) == ("Be brief.", "Be brief.")


def test_start_sends_both_prompts_tools_and_the_start_observation():
    async def run():
        socket = Socket()
        session = session_on(socket, auth_header="X-Key", auth_format="{key}")
        record = await session.start(config())
        return socket, session, record
    socket, session, record = asyncio.run(run())
    assert socket.headers == {"X-Key": KEY} and socket.url == G.OFFICIAL_URL
    start = socket.sent[0]
    assert start["type"] == "session.start" and start["event_id"] == G.START_EVENT_ID
    payload = start["session"]
    responses = payload["delegation"]["responses"]
    assert payload["model"] == "gpt-live-1.1" and payload["audio"] == {
        "format": {"type": "audio/pcm", "rate": 24000}, "output": {"voice": "marin"}}
    assert responses["model"] == "gpt-6-luna" and responses["tool_choice"] == "auto"
    planner_text, _, page = responses["instructions"].partition(G.PAGE_SEPARATOR)
    front, back = G.split_instructions(config().instructions, "en")
    assert (payload["instructions"], planner_text, page) == (front, back, "PAGE ### Snapshot\n- button [ref=e1]")
    assert [t["name"] for t in responses["tools"]] == ["browser_click", "finish_task"]
    assert all(t["strict"] is False and t["type"] == "function" for t in responses["tools"])
    assert "$schema" not in responses["tools"][0]["parameters"]
    assert record.model == "gpt-live-1.1" and record.notes["planner"] == "gpt-6-luna"
    assert record.tools == ("browser_click", "finish_task") and KEY not in json.dumps(record.notes)
    assert session.info.policy.finish_reply == G.FINISH_REPLY and session.info.output_items == "stream"


def test_setup_failures():
    async def start(socket):
        await session_on(socket).start(config())

    class Mismatch(Socket):
        async def send_str(self, data):
            event = json.loads(data)
            self.sent.append(event)
            if event["type"] == "session.start":
                self.queue.put_nowait({"type": "session.started", "session": {**event["session"], "model": "other"}})
            else:
                self.queue.put_nowait({"type": "session.closed", "reason": "close_requested"})

    socket = Mismatch()
    with pytest.raises(SessionError, match="contradicts") as exc:
        asyncio.run(start(socket))
    assert exc.value.kind == "infra" and socket.sent[-1] == {"type": "session.close"}

    class Refused:
        async def ws_connect(self, *a, **k):
            error = OSError("no route")
            error.status = 401
            raise error

        async def close(self):
            return None

    with pytest.raises(SessionError) as exc:
        asyncio.run(start(Refused()))
    assert exc.value.kind == "quota" and exc.value.where == "connect"


def test_missing_key(monkeypatch):
    monkeypatch.delenv(G.KEY_ENV)
    with pytest.raises(SessionError) as exc:
        asyncio.run(session_on(Socket()).start(config()))
    assert exc.value.kind == "quota"


# ------------------------------------------------------------------------------------------- events
def test_delegation_calls_are_announced_then_issued_when_the_planner_completed():
    frames = [
        {"type": "session.delegation.created", "delegation": {"id": "d1", "response_id": "r1"}, "offset_ms": 10},
        planner("d1", "response.created", response={"id": "r1", "status": "in_progress"}),
        planner("d1", "response.output_item.done", **call_item("c1")),
        planner("d1", "response.output_item.done", **call_item("c2", arguments="{not json")),
        planner("d1", "response.output_item.done", item={"type": "message"}),
        planner("d1", "response.completed", response={"id": "r1", "status": "completed", "usage": {
            "input_tokens": 100, "output_tokens": 10, "input_tokens_details": {"cached_tokens": 40}}})]

    async def run():
        session = session_on(Socket(frames))
        await session.start(config())
        events = await collect(session, until=ResponseDone)
        delivery = await session.tool_result(ToolResult("c1", (text_block("ok " + KEY),)))
        await session.request_response()
        return session, events, delivery
    session, events, delivery = asyncio.run(run())
    kinds = [type(e) for e in events]
    assert kinds == [ClockAnchor, ResponseAnnounced, Notice, ResponseStarted, Notice, ToolCallEvent, ToolCallEvent,
                     ToolCallEvent, ToolCallEvent, ResponseDone]
    assert events[1].announcement_id == events[3].announcement_id == "d1" and events[3].response_id == "r1"
    announced, issued = events[5:7], events[7:9]
    assert [e.dispatch for e in announced] == [False, False] and [e.dispatch for e in issued] == [True, True]
    assert issued[0].call.call_id == "c1" and issued[0].call.batch_id == "r1" and issued[0].call.malformed is None
    assert json.loads(issued[0].call.arguments) == {"target": "e1"}
    assert issued[1].call.malformed == G.MALFORMED_CALL and issued[1].call.answerable
    done = events[-1]
    assert done.status == "completed" and done.usage.tokens == {"input": 100, "output": 10, "cached": 40}
    sent = session._transport._ws.sent
    assert delivery == "sent" and sent[-2] == {"type": "response.item.create", "event_id": "dcx_live_1", "item": {
        "type": "function_call_output", "call_id": "c1", "output": "ok ***"}}
    assert sent[-1] == {"type": "response.create", "event_id": "dcx_live_2"}


def test_calls_of_a_failed_planner_response_are_never_issued_and_duplicates_cannot_be_answered():
    failed = {"id": "r1", "status": "failed", "error": {"code": "content_filter", "message": "blocked"}}
    frames = [
        {"type": "session.delegation.created", "delegation": {"id": "d1"}},
        planner("d1", "response.created", response={"id": "r1"}),
        planner("d1", "response.output_item.done", **call_item("c1")),
        planner("d1", "response.failed", response=failed),
        planner("d1", "response.created", response={"id": "r2"}),
        planner("d1", "response.output_item.done", **call_item("c1")),
        planner("d1", "response.output_item.done", **call_item("c1")),
        planner("d1", "response.output_item.done", **call_item(None)),
        planner("d1", "response.completed", response={"id": "r2"})]

    async def run():
        session = session_on(Socket(frames))
        await session.start(config())
        return [e for e in await collect(session, until=ResponseDone, times=2) if isinstance(e, (ToolCallEvent, ResponseDone))]
    events = asyncio.run(run())
    first_done = next(i for i, e in enumerate(events) if isinstance(e, ResponseDone))
    assert [e.dispatch for e in events[:first_done]] == [False]
    assert events[first_done].status == "failed" and events[first_done].error.kind == "failed_response"
    issued = [e.call for e in events[first_done + 1:] if isinstance(e, ToolCallEvent) and e.dispatch]
    assert [(c.malformed, c.answerable) for c in issued] == [(None, True), (G.MALFORMED_CALL, False),
                                                           (G.MALFORMED_CALL, False)]
    assert events[-1].status == "completed" and not events[-1].usage.complete


def test_input_transcript_runs_and_the_user_turn():
    frames = [
        {"type": "session.input_transcript.delta", "delta": "Open ", "start_ms": 100, "end_ms": 300},
        {"type": "session.input_transcript.delta", "delta": "it", "start_ms": 300, "end_ms": 500},
        audio(SILENT),
        {"type": "session.input_transcript.delta", "delta": " now", "start_ms": 500, "end_ms": 700},
        {"type": "session.output_transcript.delta", "delta": "Sure", "start_ms": 0, "end_ms": 400},
        audio(VOICED)]

    async def run(**profile):
        session = session_on(Socket(frames), **profile)
        await session.start(config())
        return (await collect(session, until=AudioOut, times=2))[1:]
    events = asyncio.run(run())
    assert [type(e) for e in events[:9]] == [SpeechStarted, InputTranscript, InputTranscript, SpeechStopped, AudioOut,
                                             SpeechStarted, InputTranscript, SpeechStopped, OutputTranscript]
    runs = [e for e in events if isinstance(e, InputTranscript)]
    assert [(e.item_id, e.text, e.start_ms, e.final) for e in runs] == [
        ("live_segment_1", "Open ", 100, False), ("live_segment_1", "it", 300, False),
        ("live_segment_2", " now", 500, False)]
    assert runs[0].extra == {"anchor": "session_started", "blank_counts": True}
    assert (events[8].text, events[8].start_ms, events[8].final) == ("Sure", 0, False)
    out = [e for e in events if isinstance(e, AudioOut)]
    assert [(e.stream_ms, len(e.pcm), e.response_id) for e in out] == [(0.0, 4800, None), (100.0, 4800, None)]
    # under the gap rule other frames do not end a run; silence on the wire does
    gap = asyncio.run(run(transcript_split_rule="gap", transcript_gap_s=30.0))
    assert {e.item_id for e in gap if isinstance(e, InputTranscript)} == {"live_segment_1"}
    assert not any(isinstance(e, SpeechStopped) for e in gap)


def test_user_turn_ends_after_the_gap_without_frames():
    async def run():
        socket = Socket([{"type": "session.input_transcript.delta", "delta": "Hi", "start_ms": 0, "end_ms": 100}])
        session = session_on(socket, transcript_split_rule="gap", transcript_gap_s=0.05)
        await session.start(config())
        began = time.monotonic()
        events = await collect(session, until=SpeechStopped)
        return events, time.monotonic() - began
    events, took = asyncio.run(run())
    assert isinstance(events[-1], SpeechStopped) and 0.04 <= took < 1.0


def test_first_audio_append_is_reported_at_once():
    async def run():
        socket = Socket()
        session = session_on(socket)
        await session.start(config())
        stream = session.events()
        first = await stream.__anext__()
        await session.send_audio(b"\x00\x00" * 2400)
        second = await asyncio.wait_for(stream.__anext__(), 1.0)
        await stream.aclose()
        return first, second, socket.sent[-1]
    first, second, sent = asyncio.run(run())
    assert (first.name, second.name) == ("session_started", "first_audio_append")
    assert sent["type"] == "session.input_audio.append" and len(base64.b64decode(sent["audio"])) == 4800


# ------------------------------------------------------------------------------------------- failures
@pytest.mark.parametrize("envelope, kind", [
    ({"type": "error", "error": {"code": "invalid_api_key", "message": "bad key"}}, "quota"),
    ({"type": "error", "error": {"code": "rate_limit_exceeded", "message": "Rate limit reached"}}, "rate_limit"),
    ({"type": "error", "error": {"code": "permission_error", "message": "rate limit"}}, "quota"),
    ({"type": "error", "error": {"code": "server_error", "message": "boom"}}, "infra"),
    ({"type": "error", "error": {"status": 503}}, "infra"),
    ({"type": "error", "error": {"code": "weird", "message": "?"}}, "protocol"),
    ({"type": "response.failed", "response": {"status": "failed", "error": {"code": "content_filter"}}}, None),
    ({"type": "response.incomplete", "response": {"status": "incomplete", "reason": "max_output_tokens"}}, None)])
def test_failure_classification(envelope, kind):
    failure = G.classify_failure(envelope, "error")
    assert (failure.kind if failure else None) == kind
    if kind == "rate_limit":
        assert failure.details["rate_limit"]["retry_after_s"] is None


@pytest.mark.parametrize("frame, kind", [
    ({"type": "error", "error": {"code": "rate_limit_exceeded", "message": "slow down"}}, "rate_limit"),
    ({"type": "session.finalized"}, "protocol"),
    ({"type": "session.closed", "reason": "expired"}, "infra"),
    ({"type": "session.closed", "reason": "melted"}, "protocol"),
    ({"type": "session.output_audio.delta", "delta": "AA=="}, "infra"),
    ({"type": "session.input_transcript.delta", "delta": "x", "start_ms": 5, "end_ms": 1}, "infra"),
    ("{not json", "infra"),
    (planner("d9", "response.created", response={"id": "r1"}), "infra"),
    (planner("d1", "response.completed", response={"id": "r1", "status": "weird"}), "protocol")])
def test_provider_failures_end_the_event_stream(frame, kind):
    async def run():
        session = session_on(Socket([{"type": "session.note"}, frame]))
        await session.start(config())
        return await collect(session)
    with pytest.raises(SessionError) as exc:
        asyncio.run(run())
    assert exc.value.kind == kind


def test_an_account_failure_outranks_a_rate_limit_and_a_content_close_is_the_models_outcome():
    session = G.DelegatingRealtimeSession(PROFILE)
    session._remember(SessionError("a", "infra"))
    session._remember(SessionError("b", "rate_limit"))
    session._remember(SessionError("c", "infra"))
    assert session._failure.kind == "rate_limit"
    session._remember(SessionError("d", "quota"))
    session._remember(SessionError("e", "rate_limit"))
    assert str(session._failure) == "d"

    async def run():
        session = session_on(Socket([{"type": "session.note"}, {"type": "session.closed", "reason": "content"}]))
        await session.start(config())
        return await collect(session, until=ProviderError)
    events = asyncio.run(run())
    assert events[-1].error.kind == "content" and events[-1].failure is None
    assert [e.name for e in events if isinstance(e, Notice)] == ["unknown_event"]


# ------------------------------------------------------------------------------------------- close and usage
def test_close_handshake_usage_and_late_failure():
    completed = planner("d1", "response.completed", response={"id": "r1", "usage": {
        "input_tokens": 1_000_000, "output_tokens": 100_000, "input_tokens_details": {"cached_tokens": 500_000}}})
    frames = [{"type": "session.delegation.created", "delegation": {"id": "d1", "response_id": "r1"}},
              planner("d1", "response.created", response={"id": "r1"}), completed,
              {"type": "session.usage.updated", "usage": {"seconds": 3}}]

    async def run(late=()):
        socket = Socket(frames, react=lambda e: late if e["type"] == "session.close" else ())
        session = session_on(socket)
        await session.start(config())
        await collect(session, until=ResponseDone)
        return socket, await session.close(), session
    socket, usage, session = asyncio.run(run())
    assert socket.sent[-1] == {"type": "session.close"}
    assert usage.seconds["billable"] == 7 and usage.complete and usage.currency == "USD"
    assert usage.tokens == {"input_tokens": 1_000_000, "cached_tokens": 500_000, "output_tokens": 100_000}
    assert usage.cost == pytest.approx(7 * 0.05 / 60 + 0.5 * 0.10 + 0.5 * 0.01 + 0.1 * 0.50)
    assert session.connection_seconds() == pytest.approx(session._closed_at - session._connected_at)
    with pytest.raises(SessionError) as exc:  # a failure first seen while closing still counts
        asyncio.run(run(late=({"type": "error", "error": {"code": "rate_limit_exceeded", "message": "x"}},)))
    assert exc.value.kind == "rate_limit" and exc.value.where == "close"
    assert exc.value.details["usage"].tokens["input_tokens"] == 1_000_000


# ------------------------------------------------------------------------------------------- the stream strategy
class Host:
    """A voice link as the strategy sees it, on a hand-moved clock."""

    def __init__(self, **options):
        self.info = G.INFO
        self.session = SimpleNamespace(output_options={"voice_peak_min": 0.02, "voice_gap_s": 0.5,
                                                       "transcript_lead_ms": 900, "response_prefix": "live_voice",
                                                       **options})
        self.rate, self.tick_s, self.now, self.events, self.seq = 24000, 0.01, 0.0, [], 3
        self.clock = SimpleNamespace(raw=lambda: self.now, now=lambda: round(self.now, 3))

    def emit(self, event):
        self.events.append(event)

    def latest_seq(self):
        return self.seq

    def response_seq(self, response_id):
        return self.seq

    def begin_response(self, response_id, *, kind="model", t=None, requested=False):
        self.events.append(ResponseBegan(round(t, 3), response_id=response_id, seq=self.seq, kind=kind))
        return self.seq

    def end_response(self, response_id, *, status, t=None, kind="model", latency_from=None):
        self.events.append(ResponseEnded(round(t, 3), response_id=response_id, seq=self.seq, status=status, kind=kind))


def feed(strategy, host, at, sample, seconds=0.1, stream_ms=0.0):
    host.now = at
    asyncio.run(strategy.on_event(AudioOut(time.monotonic(), pcm=sample * int(seconds * 24000), stream_ms=stream_ms)))


def test_peak():
    assert peak_of(VOICED * 10) == round(3000 / 32768, 5) and peak_of(SILENT * 10) == 0.0 and peak_of(b"") == 0.0
    assert peak_of(b"\x00\x80") == 1.0


def test_voice_runs_playback_and_speech_at_the_end():
    host = Host()
    strategy = StreamOutput(host)
    feed(strategy, host, 1.00, SILENT, stream_ms=1000)                 # outside a run: dropped
    feed(strategy, host, 1.10, VOICED, stream_ms=1100)                 # opens live_voice/1
    strategy.tick(1.105)
    feed(strategy, host, 1.20, SILENT, stream_ms=1200)                 # silence inside the run is played
    feed(strategy, host, 1.30, VOICED, stream_ms=1300)
    for t in (1.35, 1.40, 1.45):
        strategy.tick(t)                                               # 0.3 s received at 1.105: ends at 1.405
    feed(strategy, host, 1.50, VOICED, 0.4, stream_ms=1400)            # the item played out: a new run
    strategy.tick(1.51)
    asyncio.run(strategy.on_event(OutputTranscript(0.0, text="Hello", final=False, start_ms=250, end_ms=400)))
    asyncio.run(strategy.on_event(OutputTranscript(0.0, text=" there", final=False, start_ms=520, end_ms=700)))
    asyncio.run(strategy.on_event(OutputTranscript(0.0, text=" lost", final=False, start_ms=5000, end_ms=5100)))
    assert [(s.seq, s.start_t, round(s.end_t, 3)) for s in strategy.speech_spans(1.6)] == [(3, 1.105, 1.405),
                                                                                         (3, 1.51, 1.6)]
    host.now = 1.7
    strategy.freeze(1.7)                                               # the second run is cut after 0.19 s
    by_type = lambda kind: [e for e in host.events if isinstance(e, kind)]  # noqa: E731
    assert (strategy.unvoiced_frames, strategy.unvoiced_samples) == (1, 2400)
    began = by_type(ResponseBegan)  # at the arrival of the run's first packet (measured on the real clock)
    assert [(e.response_id, e.kind) for e in began] == [("live_voice/1", "voice"), ("live_voice/2", "voice")]
    assert [e.t for e in began] == pytest.approx([1.1, 1.5], abs=0.02)
    assert [(e.item_id, e.t) for e in by_type(PlaybackStarted)] == [("live_voice/1/pcm", 1.105),
                                                                    ("live_voice/2/pcm", 1.51)]
    ends = by_type(PlaybackEnded)
    assert [(e.t, e.reason, e.played_ms, e.received_ms, e.extra) for e in ends] == [
        (1.405, "finished", 300, 300, {"cut_source": None}), (1.7, "episode_end", 189, 400, {"cut_source": "local"})]
    assert [(e.response_id, e.status, e.kind) for e in by_type(ResponseEnded)] == [
        ("live_voice/1", "completed", "voice"), ("live_voice/2", "cancelled", "voice")]
    assert len(by_type(VoiceAudio)) == 4
    speech = by_type(AgentSpeech)
    assert [(e.item_id, e.text, e.status, e.audio_start_t, e.duration_s, e.t) for e in speech] == [
        ("live_voice/1/pcm", "Hello", "completed", 1.105, 0.3, 1.405),
        ("live_voice/2/pcm", " there", "incomplete", 1.51, 0.4, 1.7)]
    played = by_type(AgentSpeechPlayed)
    assert [(e.played_text, e.played_ms, e.extra["output_stream_start_ms"]) for e in played] == [
        ("Hello", 300, 1100), (" there", 189, 1400)]


def test_a_run_closes_after_the_voice_gap_and_options_come_from_the_session():
    host = Host(voice_gap_s=0.2, response_prefix="voice")
    strategy = StreamOutput(host)
    feed(strategy, host, 1.0, VOICED, 1.0)
    strategy.tick(1.0)
    feed(strategy, host, 1.1, SILENT)
    feed(strategy, host, 1.3, SILENT)                                  # 0.3 s after the last voiced packet
    feed(strategy, host, 1.4, VOICED)                                  # still playing, but the gap has passed
    assert [e.response_id for e in host.events if isinstance(e, ResponseBegan)] == ["voice/1", "voice/2"]
    assert strategy.unvoiced_frames == 1
