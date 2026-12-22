"""The Qwen sessions: provider failure classes, redaction, usage, the function-call state of Qwen Realtime,
the frames of Qwen Live, and voice runs in a continuous output stream. All frames and texts are invented."""
from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace

import aiohttp
import pytest

from duplexcua.agents import registry
from duplexcua.agents.realtime import dashscope, qwen, qwen_live
from duplexcua.api import (AudioOut, ClockAnchor, InputTranscript, Notice, OutputTranscript, ProviderError,
                           ResponseDone, ResponseStarted, SessionConfig, SessionError, SpeechStarted, ToolCallEvent,
                           ToolResult, ToolResultAcknowledged, ToolSpec, text_block)
from duplexcua.runner.annotate import annotate
from duplexcua.runner.events import AgentSpeech, AgentSpeechPlayed, PlaybackEnded, ResponseBegan, ResponseEnded
from duplexcua.runner.output import runs

HOST = "Demo-Workspace.aliyuncs.com"
KEY = "sk-not-a-real-key"
WORKSPACE = "ws-not-a-real-id"
PROFILE = {"protocol": "qwen_realtime", "model": qwen.DEFAULT_MODEL, "host": HOST}
LIVE_PROFILE = {"protocol": "qwen_live", "model": qwen_live.DEFAULT_MODEL, "host": HOST}
TOOLS = (ToolSpec("browser_click", "Click", {"type": "object", "properties": {"target": {"type": "string"}}}),)
CANCELLED_REQUEST = {"type": "error", "error": {"type": "invalid_request_error", "param": "response",
                                                "event_id": "dcx_rc1", "message": "Response cancelled by new input"}}


class Socket:
    """An in-memory WebSocket: ``script(socket, frame)`` runs for every frame the client sends."""

    def __init__(self, script=None):
        self.sent, self.script, self.close_code = [], script, None
        self.incoming: asyncio.Queue = asyncio.Queue()

    def put(self, *frames):
        for frame in frames:
            self.incoming.put_nowait(aiohttp.WSMessage(aiohttp.WSMsgType.TEXT, json.dumps(frame), None))

    async def send_str(self, text):
        frame = json.loads(text)
        self.sent.append(frame)
        if self.script:
            await self.script(self, frame)

    async def receive(self):
        return await self.incoming.get()

    async def close(self):
        self.incoming.put_nowait(aiohttp.WSMessage(aiohttp.WSMsgType.CLOSED, None, None))


class HandshakeRefused(Exception):
    """Stands in for the HTTP client's handshake error: it carries the HTTP status."""


def http(socket, error=None):
    async def ws_connect(url, **kwargs):
        socket.url, socket.headers = url, kwargs["headers"]
        if error:
            raise error
        return socket

    async def close():
        return None
    return lambda: SimpleNamespace(ws_connect=ws_connect, close=close)


async def realtime_setup(socket, frame):
    if frame["type"] == "session.update":
        socket.put({"type": "session.updated", "session": {**frame["session"], "echo": f"{KEY} {HOST} {WORKSPACE}"}})
    elif frame["type"] == "conversation.item.create" and frame["item"]["type"] == "message":
        socket.put({"type": "conversation.item.created", "item": frame["item"]})


def config(observation="### Snapshot\n- button"):
    from duplexcua.api import Observation
    return SessionConfig(instructions=f"Help the user. Workspace {HOST}.", tools=TOOLS,
                         initial_observation=Observation("obs0001", (text_block(observation),)))


@pytest.fixture
def credentials(monkeypatch):
    monkeypatch.setenv(dashscope.KEY_ENV, KEY)
    monkeypatch.setenv(dashscope.WORKSPACE_ENV, WORKSPACE)


async def started(script=realtime_setup, profile=PROFILE):
    socket = Socket(script)
    socket.put({"type": "session.created", "session": {}})
    session = registry.create_session(profile)
    session._http_session = http(socket)
    record = await session.start(config())
    return session, socket, record


# ------------------------------------------------------------------------------------------- shared
@pytest.mark.parametrize("error, kind", [
    ({"code": "Arrearage", "message": "x"}, "quota"), ({"code": "InvalidApiKey", "message": "x"}, "quota"),
    ({"code": "Throttling", "message": "x"}, "rate_limit"), ({"code": "DataInspectionFailed", "message": "x"}, None),
    ({"code": "input_audio_buffer.append", "message": "x"}, "infra"),
    ({"code": "DataInspectionFailed", "message": "blocked 403"}, None),
    ({"code": "DataInspectionFailed", "message": "Throttling"}, None),
    ({"status": 429, "message": "blocked 403"}, "rate_limit"), ({"type": "Throttling", "message": "余额"}, "rate_limit"),
    ({"status": "403", "message": "Throttling"}, "quota"), ({"message": "Throttling", "event_id": "403"}, "rate_limit"),
])
def test_provider_failures_are_classified_by_code_before_message(error, kind):
    failure = dashscope.provider_failure({"type": "error", "error": error}, "test")
    assert (failure.kind if failure else None) == kind
    if kind == "rate_limit":
        assert failure.details["rate_limit"]["where"] == "test"


def test_nested_failures_are_found():
    wrapped = {"type": "response.done", "response": {"status": "failed", "status_details": {
        "type": "failed", "error": {"code": "Throttling.RateQuota", "message": "slow down"}}}}
    assert dashscope.provider_failure(wrapped, "test").kind == "rate_limit"


def test_redaction_of_key_host_and_workspace():
    redaction = dashscope.Redaction(KEY, HOST, WORKSPACE)
    text = f"key {KEY} host {HOST.lower()} label demo-workspace id {WORKSPACE}"
    assert redaction.scrub({"a": [text], KEY: 1}) == {"a": ["key *** host <WS> label <WS> id <WS>"], "***": 1}
    escaped = json.dumps({"q": HOST})
    assert redaction.scrub_arguments(escaped) == json.dumps({"q": "<WS>"})
    assert redaction.scrub_arguments('{"q": "plain"}') == '{"q": "plain"}'
    assert redaction.scrub_arguments("not json " + KEY) == "not json ***"


@pytest.mark.parametrize("host, official", [("a.aliyuncs.com", True), ("a.b-c.aliyuncs.com", True),
                                            ("aliyuncs.com", False), ("a.aliyuncs.com.example", False),
                                            ("-a.aliyuncs.com", False)])
def test_workspace_host_names(host, official):
    assert dashscope.official_host(host) is official


def test_profiles():
    registry.validate_profile(PROFILE)
    registry.validate_profile({**LIVE_PROFILE, "delegation": "none", "page": "user_item"})
    registry.validate_profile({"protocol": "qwen_realtime", "model": "m", "endpoint": "wss://server.example/rt",
                               "auth_header": "api-key", "auth_format": "{key}", "headers": {"X-Client": "bench"}})
    for bad in ({"protocol": "qwen_realtime", "model": "m"}, {**PROFILE, "endpoint": "wss://server.example/rt"},
                {**PROFILE, "page": "nowhere"}, {**LIVE_PROFILE, "delegation": "server"},
                {**PROFILE, "auth_format": "Bearer"}, {**PROFILE, "host": "a b"},
                {"protocol": "qwen_realtime", "model": "m", "endpoint": "https://server.example/rt"}):
        with pytest.raises(ValueError):
            registry.validate_profile(bad)


def test_connect_headers_warnings_and_failures(credentials, monkeypatch):
    async def main():
        session, socket, record = await started(profile={**PROFILE, "auth_header": "api-key", "auth_format": "{key}",
                                                         "headers": {"X-Client": "bench"}})
        assert socket.headers == {"X-Client": "bench", "api-key": KEY}
        assert socket.url == f"wss://{HOST}/api-ws/v1/realtime?model={qwen.DEFAULT_MODEL}"
        assert record.endpoint == f"wss://<WS>/api-ws/v1/realtime?model={qwen.DEFAULT_MODEL}"
        assert "warnings" not in record.notes and set(session.secrets()) >= {KEY, HOST, WORKSPACE}
        with pytest.warns(UserWarning, match="not a DashScope workspace host"):
            _, socket, record = await started(profile={**PROFILE, "host": "voice.internal.example"})
        assert record.notes["warnings"] and socket.headers == {"Authorization": "Bearer " + KEY}
        for status, kind in ((401, "quota"), (403, "quota"), (429, "rate_limit"), (503, "infra")):
            session = registry.create_session(PROFILE)
            error = HandshakeRefused(f"{status}, message='Invalid response status', url='wss://{HOST}/'")
            error.status = status
            session._http_session = http(Socket(), error)
            with pytest.raises(SessionError) as caught:
                await session.start(config())
            assert caught.value.kind == kind and caught.value.where == "connect" and KEY not in str(caught.value)
        monkeypatch.delenv(dashscope.KEY_ENV)
        with pytest.raises(SessionError) as caught:
            await registry.create_session(PROFILE).start(config())
        assert caught.value.kind == "quota"
    asyncio.run(main())


# ------------------------------------------------------------------------------------------- Qwen Realtime
def test_realtime_setup_payload_and_start_page(credentials):
    async def main():
        session, socket, record = await started()
        update, page = socket.sent
        s = update["session"]
        assert (s["modalities"], s["voice"], s["input_audio_format"], s["output_audio_format"]) == (
            ["text", "audio"], "Tina", "pcm", "pcm")
        assert s["turn_detection"] == qwen.TURN_DETECTION and s["tool_choice"] == "auto"
        assert s["instructions"] == "Help the user. Workspace <WS>." and s["tools"][0]["name"] == "browser_click"
        assert page == {"type": "conversation.item.create", "item": {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "### Snapshot\n- button"}]}}
        assert record.session_echo["echo"] == "*** <WS> <WS>" and session.info.initial_observation_channel == "item"
        session, socket, _ = await started(profile={**PROFILE, "page": "instructions"})
        assert [f["type"] for f in socket.sent] == ["session.update"]
        assert socket.sent[0]["session"]["instructions"].endswith("\n\n### Snapshot\n- button")
        assert session.info.initial_observation_channel == "instructions"
        await session.send_audio(b"\x01\x00" * 320)
        assert socket.sent[-1] == {"type": "input_audio_buffer.append", "audio": base64.b64encode(b"\x01\x00" * 320).decode()}
    asyncio.run(main())


def test_token_usage_with_both_spellings_and_duplicates(credentials):
    def done(rid, singular):
        detail = "_token_details" if singular else "_tokens_details"
        return {"type": "response.done", "response": {"id": rid, "status": "completed", "usage": {
            "input_tokens": 9, "output_tokens": 4, "total_tokens": 13,
            "input" + detail: {"audio_tokens": 3, "text_tokens": 4, "image_tokens": 2},
            "output" + detail: {"audio_tokens": 3, "text_tokens": 1}}}}

    async def main():
        session, socket, _ = await started()
        for rid, singular in (("a", True), ("b", False), ("a", True)):
            socket.put(done(rid, singular))
            session._decode(0.0, await session._receive())
        socket.put({"type": "future.info"})
        assert [type(e) for e in session._decode(0.0, await session._receive())] == [Notice]
        usage = await session.close()
        assert usage.tokens["audio_out"] == 6 and usage.complete and usage.currency == "CNY"
        assert usage.cost == pytest.approx(2 * (3 * 6.781 + 4 * 1.677 + 2 * 1.677 + 3 * 13.636 + 5.104) / 1e6)
        assert usage.raw["unknown_server_events"] == {"future.info": 1}
        assert qwen.token_counts({"input_tokens": 1})[1] is False
    asyncio.run(main())


def call_item(call_id="c1"):
    return {"id": "fc-" + call_id, "type": "function_call", "status": "completed", "call_id": call_id,
            "name": "browser_click", "arguments": "{}"}


def rejection(call_id="c1"):
    return {"type": "error", "error": {"type": "invalid_request_error", "param": "call_id",
                                       "message": f"Unknown function call id: {call_id}"}}


async def issue(session, socket, announce="response.output_item.done"):
    socket.put({"type": "response.created", "response": {"id": "r1"}},
               {"type": announce, "response_id": "r1", "item": call_item()} if announce.startswith("response.")
               else {"type": announce, "item": call_item()})
    events = []
    for _ in range(2):
        events += session._decode(0.0, await session._receive())
    return events


@pytest.mark.parametrize("announce", ["response.output_item.done", "conversation.item.created",
                                      "conversation.item.added"])
def test_a_call_is_issued_once_and_belongs_to_the_response_in_progress(credentials, announce):
    async def main():
        session, socket, _ = await started()
        events = await issue(session, socket, announce)
        assert isinstance(events[0], ResponseStarted)
        call, = [e.call for e in events if isinstance(e, ToolCallEvent)]
        assert (call.call_id, call.response_id, call.arguments) == ("c1", "r1", "{}")
        socket.put({"type": "response.output_item.done", "response_id": "r1", "item": call_item()},
                   {"type": "conversation.item.added", "item": call_item()})
        assert session._decode(0.0, await session._receive()) == []
        assert session._decode(0.0, await session._receive()) == []
    asyncio.run(main())


@pytest.mark.parametrize("input_frame", [
    {"type": "input_audio_buffer.speech_started", "item_id": "u1", "audio_start_ms": 10},
    {"type": "conversation.item.created", "item": {"type": "message", "role": "user", "id": "u1"}}])
def test_output_rejected_after_new_input_is_superseded(credentials, input_frame):
    async def main():
        session, socket, _ = await started()
        await issue(session, socket)
        assert not session._is_benign_error(rejection())  # nothing was sent yet
        socket.put(input_frame)
        session._decode(0.0, await session._receive())
        assert not session._is_benign_error(rejection())
        assert await session.tool_result(ToolResult("c1", (text_block(f"done at {HOST}"),))) == "sent"
        assert socket.sent[-1]["item"] == {"type": "function_call_output", "call_id": "c1", "output": "done at <WS>"}
        assert not session.accepts_response_request()  # the server has neither confirmed nor rejected it
        socket.put(rejection())
        event, = session._decode(0.0, await session._receive())
        assert isinstance(event, ProviderError) and event.refused == "tool_result" and event.failure is None
        assert event.data["call_id"] == "c1" and event.data["output_delivered"] is False
        assert session.accepts_response_request() and session.cancelled_outputs[0]["tool_name"] == "browser_click"
        socket.put(rejection())  # a second rejection of the same call is a provider failure
        with pytest.raises(SessionError):
            session._decode(0.0, await session._receive())
    asyncio.run(main())


def test_confirmed_output_and_uninterrupted_output_allow_a_request(credentials):
    async def main():
        session, socket, _ = await started()
        await issue(session, socket)
        assert await session.tool_result(ToolResult("c1", (text_block("ok"),))) == "sent"
        assert session.accepts_response_request()  # not interrupted
        await session.request_response()
        assert socket.sent[-1] == {"type": "response.create", "event_id": "dcx_rc1"}
        socket.put({"type": "input_audio_buffer.speech_started", "item_id": "u1", "audio_start_ms": 10})
        started_event, = session._decode(0.0, await session._receive())
        assert isinstance(started_event, SpeechStarted)
        assert (started_event.item_id, started_event.server_item_id) == ("qwen-vad-1", "u1")
        assert not session.accepts_response_request()
        socket.put({"type": "conversation.item.created", "item": {"type": "function_call_output", "call_id": "c1"}})
        ack, = session._decode(0.0, await session._receive())
        assert isinstance(ack, ToolResultAcknowledged) and session.accepts_response_request()
        assert not session._is_benign_error(rejection())  # a confirmed output cannot be rejected benignly
    asyncio.run(main())


def test_result_sent_after_its_rejection_is_superseded(credentials):
    async def main():
        session, socket, _ = await started()
        await issue(session, socket)
        call = session._calls["c1"]
        call.interrupted_by_input = call.interrupted_before_output = call.output_sending = True
        socket.put(rejection())
        session._decode(0.0, await session._receive())
        assert await session.tool_result(ToolResult("c1", (text_block("late"),))) == "superseded"
    asyncio.run(main())


@pytest.mark.parametrize("changes", [{"event_id": "other_rc3"}, {"message": "Response request rejected"},
                                     {"param": "session"}, {"type": "server_error"}])
def test_only_a_cancelled_response_request_is_benign(credentials, changes):
    async def main():
        session, socket, _ = await started()
        socket.put(CANCELLED_REQUEST)
        event, = session._decode(0.0, await session._receive())
        assert isinstance(event, ProviderError) and event.refused == "response" and event.failure is None
        socket.put({**CANCELLED_REQUEST, "error": {**CANCELLED_REQUEST["error"], **changes}})
        with pytest.raises(SessionError):
            session._decode(0.0, await session._receive())
        assert session.protocol_errors == 1
    asyncio.run(main())


def test_benign_errors_never_mask_account_or_rate_failures(credentials):
    async def main():
        session, socket, _ = await started()
        for extra in ({"code": "Throttling"}, {"code": "InvalidApiKey"}):
            socket.put({**CANCELLED_REQUEST, "error": {**CANCELLED_REQUEST["error"], **extra}})
            with pytest.raises(SessionError) as caught:
                session._decode(0.0, await session._receive())
            assert caught.value.kind in ("rate_limit", "quota")
    asyncio.run(main())


def test_failed_responses_and_content_decisions(credentials):
    def failed(code):
        return {"type": "response.done", "response": {"id": "r1", "status": "failed", "status_details": {
            "type": "failed", "error": {"code": code, "message": "no"}}}}

    async def main():
        session, socket, _ = await started()
        socket.put(failed("DataInspectionFailed"))
        notice, done = session._decode(0.0, await session._receive())
        assert isinstance(notice, Notice) and notice.name == "model_error"
        assert isinstance(done, ResponseDone) and done.error.kind == "content" and done.failure is None
        socket.put(failed("InternalError"))
        done, = session._decode(0.0, await session._receive())
        assert done.error is None and done.failure.kind == "infra" and done.failure.where == "response"
        socket.put({"type": "error", "error": {"code": "DataInspectionFailed", "message": "no"}})
        event, = session._decode(0.0, await session._receive())
        assert isinstance(event, ProviderError) and event.error.kind == "content"
        with pytest.raises(SessionError) as caught:
            await session.close()  # the provider failure seen earlier is reported once everything is closed
        assert caught.value.where == "close" and caught.value.details["usage"].seconds["connection"] >= 0
    asyncio.run(main())


@pytest.mark.parametrize("frame", [
    {"type": "response.done", "response": {"id": "r1", "status": "odd"}},
    {"type": "response.created", "response": {}},
    {"type": "response.output_item.done", "item": {"type": "function_call", "status": "completed", "id": "x"}},
    {"type": "input_audio_buffer.speech_started", "item_id": "u1", "audio_start_ms": -1},
    {"type": "response.audio.delta", "item_id": "m1", "delta": "@@"},
    {"type": "error", "error": {}}])
def test_malformed_frames_are_protocol_failures(credentials, frame):
    async def main():
        session, socket, _ = await started()
        socket.put(frame)
        with pytest.raises(SessionError) as caught:
            await session._receive()
        assert caught.value.kind == "protocol" and session.protocol_errors >= 1
    asyncio.run(main())


def test_content_decision_during_setup_is_the_first_event(credentials):
    async def script(socket, frame):
        if frame["type"] == "session.update":
            socket.put({"type": "error", "error": {"code": "DataInspectionFailed", "message": "no"}})

    async def main():
        session, _, _ = await started(script)
        event = await asyncio.wait_for(session.events().__anext__(), 1)
        assert isinstance(event, ProviderError) and event.error.kind == "content" and event.data["during"] == "setup"
    asyncio.run(main())


def test_cancelled_request_during_setup_is_a_failure(credentials):
    async def script(socket, frame):
        if frame["type"] == "session.update":
            socket.put(CANCELLED_REQUEST)

    async def main():
        with pytest.raises(SessionError, match="cancelled by new input"):
            await started(script)
    asyncio.run(main())


# ------------------------------------------------------------------------------------------- Qwen Live
def live_events(session, frame_events):
    """The events of a frame without the clock anchors the session reports along the way."""
    return [e for e in frame_events if not isinstance(e, ClockAnchor)]


async def live_setup(socket, frame):
    if frame["type"] == "session.update":
        socket.put({"type": "session.updated", "session": dict(frame["session"])})
    elif frame["type"] == "session.close":
        socket.put({"type": "session.closed", "reason": "close_requested", "usage": {"seconds": 18.359}})


def live_call(call_id, name="browser_click", arguments="{}", kind="response.output_item.done"):
    return {"type": "session.event", "event": {"type": kind, "response_id": "srv-1", "item": {
        "type": "function_call", "name": name, "call_id": call_id, "arguments": arguments, "status": "completed"}}}


def test_live_setup_close_and_usage(credentials):
    async def main():
        session, socket, record = await started(live_setup, LIVE_PROFILE)
        update, = socket.sent
        s = update["session"]
        assert update["event_id"] == "qwen_live_1" and s["turn_detection"] == {"type": "duplex"}
        assert (s["model"], s["voice"], s["delegation"]) == (qwen_live.DEFAULT_MODEL, "yunshu", {"type": "client"})
        assert s["instructions"] == "Help the user. Workspace <WS>." + qwen_live.PAGE_SEPARATOR + "### Snapshot\n- button"
        assert socket.url.endswith("/api-ws/v1/live?model=qwen-audio-3.1-live") and not record.notes["config_echo_missing"]
        assert session.usage().cost == 0.0
        socket.put({"type": "session.usage.updated", "usage": {"seconds": 0.51}})
        await session._receive()
        assert session.usage().cost == round(3 * qwen_live.PRICE_CNY_PER_S, 6)  # the billing floor
        await session.tool_result(ToolResult("c1", (text_block("ok"),)))
        assert socket.sent[-1]["type"] == "session.item.create" and socket.sent[-1]["event_id"] == "qwen_live_2"
        usage = await session.close()
        assert socket.sent[-1]["type"] == "session.close"
        assert usage.seconds["session"] == 18.359 and usage.complete and usage.cost == round(18.359 * 0.005177, 6)
        session, socket, _ = await started(live_setup, {**LIVE_PROFILE, "delegation": "none", "page": "user_item"})
        assert "delegation" not in socket.sent[0]["session"] and socket.sent[1]["type"] == "session.item.create"
    asyncio.run(main())


def test_live_contradictory_echo_fails_and_ends_the_session(credentials):
    async def script(socket, frame):
        if frame["type"] == "session.update":
            socket.put({"type": "session.updated", "session": {**frame["session"], "voice": "another"}})
        else:
            await live_setup(socket, frame)

    async def main():
        socket = Socket(script)
        socket.put({"type": "session.created", "session": {}})
        session = registry.create_session(LIVE_PROFILE)
        session._http_session = http(socket)
        with pytest.raises(SessionError, match="session.voice"):
            await session.start(config())
        assert socket.sent[-1]["type"] == "session.close"
    asyncio.run(main())


def test_echo_comparison():
    sent = {"voice": "a", "tools": [{"name": "x", "parameters": {"type": "object"}}, {"name": "y"}], "extra": 1}
    assert qwen_live.check_echo(sent, {"voice": "a", "tools": [{"name": "y"}, {"name": "x", "parameters": {
        "type": "object"}}]}) == (["session.extra"], [])
    assert qwen_live.check_echo(sent, {**sent, "tools": [{"name": "x"}]})[1] == ["session.tools"]
    assert qwen_live.check_echo(sent, {**sent, "tools": [{"name": "x", "parameters": {}}, {"name": "y"}]})[1] == [
        "session.tools.x.parameters"]


def test_live_calls_transcripts_and_frames(credentials):
    async def main():
        session, socket, _ = await started(live_setup, LIVE_PROFILE)
        socket.put(live_call("c1", kind="response.output_item.added"), live_call("c1"),
                   live_call("c2", arguments="[1]"), live_call("c3", name=""))
        first = live_events(session, session._decode(0.0, await session._receive()))
        assert [type(e) for e in first] == [ResponseStarted, Notice, ToolCallEvent, ResponseDone]
        assert first[0].response_id == "qwen_tool/1" and first[0].kind == "tools" and first[2].call.malformed is None
        assert first[3].extra == {"call_id": "c1", "server_response_id": "srv-1"}
        assert [type(e) for e in session._decode(0.0, await session._receive())] == [Notice]  # the same call again
        for _ in range(2):
            call = next(e.call for e in session._decode(0.0, await session._receive()) if isinstance(e, ToolCallEvent))
            assert call.malformed == qwen_live.MALFORMED_CALL
        socket.put({"type": "session.input_transcript.delta", "start_ms": 300, "end_ms": 900, "delta": "Open "},
                   {"type": "session.input_transcript.delta", "start_ms": 300, "end_ms": 1300, "delta": "it"},
                   {"type": "session.usage.updated", "usage": {"seconds": 5}},
                   {"type": "session.input_transcript.delta", "start_ms": 300, "end_ms": 1500, "delta": "."},
                   {"type": "session.output_transcript.delta", "start_ms": 40, "end_ms": 400, "delta": "Sure."},
                   {"type": "session.output_audio.delta", "delta": base64.b64encode(b"\x00\x10" * 480).decode()})
        events = []
        for _ in range(6):
            events += session._decode(float(len(events)) / 100, await session._receive())
        heard = [e for e in events if isinstance(e, InputTranscript)]
        assert [e.item_id for e in heard] == ["qwen_segment/1", "qwen_segment/1", "qwen_segment/2"]
        assert heard[0].extra == {"anchor": "session_updated"} and (heard[1].start_ms, heard[1].end_ms) == (300, 1300)
        said, = [e for e in events if isinstance(e, OutputTranscript)]
        assert (said.text, said.final, said.start_ms) == ("Sure.", False, 40)
        audio, = [e for e in events if isinstance(e, AudioOut)]
        assert len(audio.pcm) == 960 and audio.item_id is None
        frames = [e.data["raw_event"] for e in events if isinstance(e, Notice) and e.name == "server_frame"]
        assert len(frames) == 6 and frames[-1]["delta"] == {"audio_bytes": 960}
    asyncio.run(main())


@pytest.mark.parametrize("frame, outcome", [
    ({"type": "session.closed", "reason": "content"}, "content"),
    ({"type": "session.closed", "reason": "expired"}, "infra"),
    ({"type": "response.event", "event": {"type": "response.done", "response": {"status": "failed", "status_details": {
        "type": "failed", "error": {"code": "DataInspectionFailed", "message": "no"}}}}}, "content"),
    ({"type": "session.event", "event": {"type": "error", "code": "Throttling", "message": "slow down"}}, "rate_limit")])
def test_live_terminal_frames(credentials, frame, outcome):
    async def main():
        session, socket, _ = await started(live_setup, LIVE_PROFILE)
        socket.put(frame)
        events = live_events(session, session._decode(0.0, await session._receive()))
        assert isinstance(events[0], Notice) and events[0].name == "server_frame"  # the frame is recorded first
        last = events[-1]
        if outcome == "content":
            assert isinstance(last, ProviderError) and last.error.kind == "content"
        else:
            assert isinstance(last, SessionError) and last.kind == outcome
    asyncio.run(main())


@pytest.mark.parametrize("frame", [
    {"type": "session.closed", "reason": "remote_shutdown"},
    {"type": "session.usage.updated", "usage": {}},
    {"type": "session.input_transcript.delta", "start_ms": 5, "end_ms": 1, "delta": "x"},
    {"type": "session.event", "event": {"type": "response.failed"}},
    {"type": "session.delegation.created", "delegation_id": "d1", "offset_ms": -1}, live_call("")])
def test_live_malformed_frames_are_protocol_failures(credentials, frame):
    async def main():
        session, socket, _ = await started(live_setup, LIVE_PROFILE)
        socket.put(frame)
        with pytest.raises(SessionError) as caught:
            await session._receive()
        assert caught.value.kind == "protocol"
    asyncio.run(main())


# ------------------------------------------------------------------------------------------- voice runs
class Host:
    """The part of a voice link an output strategy uses, on a clock the test moves."""

    rate, tick_s = 24000, 0.01
    info = qwen_live.INFO

    def __init__(self, **options):
        self.session = SimpleNamespace(stream_options={"response_prefix": "qwen_voice", **options})
        self.t, self.events, self.clock = 0.0, [], SimpleNamespace(raw=lambda: self.t, now=lambda: round(self.t, 3))

    def emit(self, event):
        self.events.append(event)

    def latest_seq(self):
        return 3

    def response_seq(self, response_id):
        return 3

    def begin_response(self, response_id, *, kind="model", t=None, requested=False):
        self.events.append(ResponseBegan(round(t, 3), response_id=response_id, seq=3, kind=kind))
        return 3

    def end_response(self, response_id, *, status, t=None, kind="model", latency_from=None):
        self.events.append(ResponseEnded(round(t, 3), response_id=response_id, seq=3, status=status, kind=kind))

    def of(self, kind):
        return [e for e in self.events if isinstance(e, kind)]


PACKET = 480  # samples: 20 ms
VOICED, SILENT = b"\x00\x10" * PACKET, b"\x00\x00" * PACKET
# Voiced / unvoiced runs of 20 ms packets as a service sends them: silence, a short phrase, a long pause, a
# sentence with short dips.
MASK = [(False, 138), (True, 15), (False, 208), (True, 15), (False, 1), (True, 13), (False, 2), (True, 1), (False, 1),
        (True, 10), (False, 1), (True, 3), (False, 92)]
CAPTIONS = [("Sure.", 2320, 2640), ("I", 6960, 6960), ("'ll", 6960, 7120), (" set", 6960, 7280), (" up", 6960, 7440),
            (" the", 6960, 7600), (" list", 6960, 7760)]


def play(stop_at=None):
    host = Host()
    strategy = runs.create(host)

    async def main():
        for voiced, packets in MASK:
            for _ in range(packets):
                if stop_at is not None and host.t >= stop_at:
                    break
                await strategy.on_event(AudioOut(host.t, pcm=VOICED if voiced else SILENT))
                strategy.tick(host.t)
                host.t = round(host.t + 0.02, 3)
        for text, start, end in CAPTIONS:
            await strategy.on_event(OutputTranscript(host.t, text=text, final=False, start_ms=start, end_ms=end))
        strategy.freeze(host.t)
    asyncio.run(main())
    return host, strategy


def test_voice_runs_and_caption_positions():
    host, strategy = play()
    assert [e.response_id for e in host.of(ResponseBegan)] == ["qwen_voice/1", "qwen_voice/2"]
    assert [e.t for e in host.of(ResponseBegan)] == [2.76, 7.22] and strategy.unvoiced_samples >= 138 * PACKET
    assert [(e.status, e.kind) for e in host.of(ResponseEnded)] == [("completed", "voice")] * 2
    assert [e.played_text for e in host.of(AgentSpeechPlayed)] == ["Sure.", "I'll set up the list"]
    speech = host.of(AgentSpeech)
    assert [(e.item_id, e.status, e.audio_start_t) for e in speech] == [
        ("qwen_voice/1/pcm", "completed", 2.76), ("qwen_voice/2/pcm", "completed", 7.22)]
    assert [e.reason for e in host.of(PlaybackEnded)] == ["finished", "finished"]


def test_caption_cutoff_shortly_into_the_second_run():
    host, _ = play(stop_at=7.32)
    first, second = host.of(AgentSpeechPlayed)
    assert first.played_text == "Sure." and second.response_id == "qwen_voice/2"
    assert second.extra["output_stream_start_ms"] == 7220 and abs(second.played_ms - 100) <= 1
    assert second.played_text == "I'll set"


@pytest.mark.parametrize("played_ms, expected", [(0, ""), (100, "I"), (160, "I'll")])
def test_caption_that_starts_before_its_run(played_ms, expected):
    host = Host()
    strategy = runs.create(host)

    async def main():
        strategy._stream_samples = 6960 * 24  # the run starts where the captions say they start
        await strategy.on_event(AudioOut(0.0, pcm=b"\x00\x10" * 24000))
        strategy.tick(0.0)
        for text, start, end in CAPTIONS[1:]:
            await strategy.on_event(OutputTranscript(0.0, text=text, final=False, start_ms=start, end_ms=end))
        host.t = played_ms / 1000
        strategy.freeze(host.t)
    asyncio.run(main())
    played, = host.of(AgentSpeechPlayed)
    assert played.played_ms == played_ms and played.played_text == expected


def test_caption_beyond_the_played_part_is_left_out():
    host = Host()
    strategy = runs.create(host)

    async def main():
        strategy._stream_samples = 2000 * 24
        await strategy.on_event(AudioOut(0.0, pcm=b"\x00\x10" * 24000))
        strategy.tick(0.0)
        await strategy.on_event(OutputTranscript(0.0, text="heard", final=False, start_ms=1950))
        await strategy.on_event(OutputTranscript(0.0, text="unplayed", final=False, start_ms=2550))
        host.t = 0.25
        assert [(s.start_t, s.end_t) for s in strategy.speech_spans(host.t)] == [(0.0, 0.25)]
        strategy.freeze(host.t)
    asyncio.run(main())
    played, = host.of(AgentSpeechPlayed)
    assert played.played_text == "heard" and played.played_ms == 250


def test_a_run_that_never_played_is_dropped():
    host = Host()
    strategy = runs.create(host)

    async def main():
        await strategy.on_event(AudioOut(0.0, pcm=VOICED))
        strategy.freeze(0.0)
    asyncio.run(main())
    assert [e.status for e in host.of(ResponseEnded)] == ["cancelled"] and not host.of(AgentSpeech)


# ------------------------------------------------------------------------------------------- receipts
def test_receipts_of_transcript_segments_on_the_session_clock():
    events = [
        {"t": 0.0, "kind": "x.qwen_live.anchor", "anchor": "session_updated", "anchor_t": -0.2},
        {"t": 0.5, "kind": "utterance_start", "utt_id": "open0", "clip_start_t": 0.0, "speech_onset_s": 0.5,
         "scheduled_t": 0.0, "duration_s": 2.0},
        {"t": 2.0, "kind": "utterance_end", "utt_id": "open0", "scheduled_t": 2.0},
        {"t": 2.2, "kind": "input_transcript", "item_id": "qwen_segment/1", "text": " ", "start_ms": 800,
         "end_ms": 1500, "anchor": "session_updated"},
        {"t": 2.4, "kind": "input_transcript", "item_id": "qwen_segment/2", "text": "Open ", "start_ms": 1500,
         "end_ms": 1900, "anchor": "session_updated"},
        {"t": 2.6, "kind": "input_transcript", "item_id": "qwen_segment/2", "text": "it", "start_ms": 1500,
         "end_ms": 2400, "anchor": "session_updated"},
        {"t": 4.0, "kind": "input_transcript", "item_id": "qwen_segment/3", "text": "later", "start_ms": 3000,
         "end_ms": 3500, "anchor": "session_updated"},
        {"t": 5.0, "kind": "agent_speech", "item_id": "qwen_voice/1/pcm", "text": "Sure, done.", "audio_start_t": 4.2},
        {"t": 5.0, "kind": "agent_speech_played", "item_id": "qwen_voice/1/pcm", "played_text": "Sure,"},
    ]
    out = annotate(events, qwen_live.INFO)
    assert out[5]["received"] == {"first": ["open0"], "complete": ["open0"]}
    assert all("received" not in out[i] for i in (3, 4, 6))
    assert out[7]["heard"] == {"t": 4.2, "text": "Sure,"}


@pytest.mark.parametrize("outcome", ["ack", "early", "rejected", "timeout"])
def test_wait_for_specific_tool_output_when_requested(credentials, outcome):
    from dataclasses import replace

    async def main():
        socket = Socket(realtime_setup)
        socket.put({"type": "session.created", "session": {}})
        session = registry.create_session(PROFILE)
        session._http_session = http(socket)
        timeout = 0.01 if outcome == "timeout" else 5
        await session.start(replace(config(), options={"output_ack_timeout_s": timeout}))
        await issue(session, socket)
        ack = {"type": "conversation.item.created", "item": {"type": "function_call_output", "call_id": "c1"}}
        if outcome == "early":
            socket.put(ack)
            session._decode(0.0, await session._receive())
        if outcome == "rejected":
            socket.put({"type": "input_audio_buffer.speech_started", "item_id": "u1", "audio_start_ms": 10})
            session._decode(0.0, await session._receive())
        pending = asyncio.create_task(session.tool_result(ToolResult("c1", (text_block("ok"),))))
        await asyncio.sleep(0)
        if outcome == "timeout":
            with pytest.raises(SessionError, match="acknowledgement timed out"):
                await pending
        else:
            if outcome != "early":
                assert not pending.done()
                socket.put(rejection() if outcome == "rejected" else ack)
                session._decode(0.0, await session._receive())
            assert await pending == ("superseded" if outcome == "rejected" else "acknowledged")
        assert not session._waiting_outputs

    asyncio.run(main())


def test_batch_ack_waits_for_pending_input_and_tools():
    from duplexcua.runner.events import Activity
    from duplexcua.runner.gate import BatchAckGate

    gate = BatchAckGate()
    assert not gate.should_request(Activity(continuation_pending=True, input_pending=("voice",)))
    assert not gate.should_request(Activity(continuation_pending=True, calls_open=1))
    assert gate.should_request(Activity(continuation_pending=True))
