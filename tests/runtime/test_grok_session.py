"""The Grok session on an in-memory socket: setup, request ids, acknowledged history edits, errors, usage."""
import asyncio
import json
from types import SimpleNamespace

import aiohttp
import pytest

from duplexcua.agents import registry
from duplexcua.agents.realtime import grok
from duplexcua.agents.realtime.grok import GrokSession, normalize_error, validate_profile
from duplexcua.agents.realtime.openai import classify_error
from duplexcua.api import (Notice, Observation, ObservationPolicy, ProviderError, ResponseDone, SessionConfig,
                           SessionError, SpeechStarted, SpeechStopped, ToolCallEvent, ToolResult, ToolSpec,
                           UsageUpdate, text_block)

KEY = "offline-grok-test-token"
SNAPSHOT = "### Ran\nclick\n### Page\n- Page URL: http://x/\n### Snapshot\n- button [ref=e{n}]"
TOOLS = (ToolSpec("browser_click", "Click", {"$schema": "x", "type": "object"}),)


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", KEY)


class Socket:
    """An in-memory WebSocket: ``script(socket, frame)`` returns the frames the server answers with."""

    def __init__(self, script=lambda s, e: ()):
        self.script, self.sent, self.inbox, self.close_code = script, [], asyncio.Queue(), 1000

    def push(self, *frames):
        for frame in frames:
            self.inbox.put_nowait(frame)

    async def send_str(self, raw):
        frame = json.loads(raw)
        self.sent.append(frame)
        if frame["type"] == "session.update":
            s = frame["session"]
            self.push({"type": "session.updated", "session": {
                **s, "model": "grok-voice-3.0",
                "audio": {side: {**s["audio"][side], "transport": "json"} for side in ("input", "output")}}})
        elif frame["type"] == "conversation.item.create":
            self.push({"type": "conversation.item.created", "item": {**frame["item"], "id": "srv-" + frame["item"]["id"]}})
        self.push(*self.script(self, frame))

    async def receive(self):
        frame = await self.inbox.get()
        if frame is None:
            return SimpleNamespace(type=aiohttp.WSMsgType.CLOSE, data=1000, extra="")
        if isinstance(frame, bytes):
            return SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=frame, extra=None)
        return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=frame if isinstance(frame, str) else json.dumps(frame),
                               extra=None)

    async def close(self):
        self.push(None)


class Http:
    def __init__(self, socket):
        self.socket, self.url, self.headers = socket, None, None

    async def ws_connect(self, url, headers, max_msg_size):
        self.url, self.headers = url, headers
        self.socket.push({"type": "session.created", "session": {}})
        return self.socket

    async def close(self):
        return None


def config(observation="start page"):
    return SessionConfig(instructions="Be brief.", tools=TOOLS,
                         initial_observation=Observation("obs0001", (text_block(observation),)),
                         observations=ObservationPolicy())


async def started(script=lambda s, e: (), **profile):
    socket = Socket(script)
    http = Http(socket)
    session = GrokSession({"model": "grok-voice-latest", **profile}, http_session=lambda: http)
    record = await session.start(config())
    return session, socket, http, record


async def events(session, n):
    out, stream = [], session.events()
    while len(out) < n:
        out.append(await asyncio.wait_for(anext(stream), 2))
    return out


def test_setup_payload_ids_and_adopted_start_page():
    async def run():
        session, socket, http, record = await started()
        assert http.url == "wss://api.x.ai/v1/realtime?model=grok-voice-latest"
        assert http.headers == {"Authorization": "Bearer " + KEY}
        update, page = socket.sent
        assert set(update["session"]) == {"instructions", "voice", "turn_detection", "input_audio_transcription",
                                          "audio", "tools"}
        assert update["session"]["turn_detection"] == grok.TURN_DETECTION and "event_id" not in update
        assert update["session"]["tools"] == [{"type": "function", "name": "browser_click", "description": "Click",
                                               "parameters": {"type": "object"}}]
        assert page["event_id"] == "dcx_x1" and page["item"]["id"] == "dcx_page0"
        assert record.model == "grok-voice-3.0" and record.notes["requested_model"] == "grok-voice-latest"
        await session.send_audio(b"\0\0" * 2400)
        assert socket.sent[-1]["event_id"] == "dcx_x2"
        # the first tool result with an observation deletes the start page under the id the server gave it
        socket.script = lambda s, e: ([{"type": "conversation.item.deleted", "item_id": e["item_id"]}]
                                      if e["type"] == "conversation.item.delete" else [])
        reader = asyncio.create_task(events(session, 1))
        await session.tool_result(ToolResult("c1", (text_block(SNAPSHOT.format(n=1)),)))
        deleted = next(e for e in socket.sent if e["type"] == "conversation.item.delete")
        assert deleted["item_id"] == "srv-dcx_page0" and deleted["event_id"] == "dcx_x3"
        notice = (await reader)[0]
        assert isinstance(notice, Notice) and notice.name == "start_page_ack"
        assert notice.data["acknowledged_id"] == "srv-dcx_page0"
    asyncio.run(run())


def test_page_in_instructions_sends_no_item():
    async def run():
        session, socket, _, record = await started(page="instructions")
        assert [e["type"] for e in socket.sent] == ["session.update"]
        assert socket.sent[0]["session"]["instructions"] == "Be brief.\n\nstart page"
        assert record.notes["page"] == "instructions"
    asyncio.run(run())


def test_fold_waits_for_acknowledgements_and_survives_a_refusal():
    async def run():
        refused = {"srv-dcx_o0002"}

        def script(s, e):
            if e["type"] != "conversation.item.delete":
                return []
            if e["item_id"] in refused:
                return [{"type": "error", "event_id": e["event_id"],
                         "error": {"type": "invalid_request_error", "message": "Item not found: " + e["item_id"]}}]
            return [{"type": "conversation.item.deleted", "item_id": e["item_id"]}]
        session, socket, _, _ = await started(script)
        reader = asyncio.create_task(events(session, 3))
        for n in (1, 2, 3):
            await session.tool_result(ToolResult(f"c{n}", (text_block(SNAPSHOT.format(n=n)),)))
        kinds = [(e["type"], e.get("item_id") or e["item"]["id"]) for e in socket.sent[2:]]
        assert kinds == [("conversation.item.delete", "srv-dcx_page0"), ("conversation.item.create", "dcx_o0001"),
                         ("conversation.item.delete", "srv-dcx_o0001"), ("conversation.item.create", "srv-dcx_o0001f"),
                         ("conversation.item.create", "dcx_o0002"), ("conversation.item.delete", "srv-dcx_o0002"),
                         ("conversation.item.create", "dcx_o0003")]
        folded = socket.sent[5]["item"]
        assert folded["output"].endswith("[snapshot of an earlier turn omitted]") and folded["call_id"] == "c1"
        got = await reader
        failure = next(e for e in got if isinstance(e, Notice) and e.name == "fold_failure")
        assert failure.data["item_id"] == "srv-dcx_o0002" and session.fold_failures == 1
        assert any(isinstance(e, ProviderError) and e.failure is None for e in got)
    asyncio.run(run())


def test_unacknowledged_edit_is_a_provider_failure(monkeypatch):
    async def run():
        monkeypatch.setattr(grok, "ACK_WAIT_S", 0.05)
        session, _, _, _ = await started()
        reader = asyncio.create_task(events(session, 1))
        with pytest.raises(SessionError, match="not acknowledged") as exc:
            await session.tool_result(ToolResult("c1", (text_block(SNAPSHOT.format(n=1)),)))
        assert exc.value.kind == "infra"
        reader.cancel()
    asyncio.run(run())


@pytest.mark.parametrize("error,kind", [
    ({"code": 429}, "rate_limit"), ({"message": "Session limit reached"}, "infra"),
    ({"code": "INTERNAL_SERVER_ERROR"}, "infra"), ({"type": 503}, "infra"), ("RATE LIMIT exceeded", "rate_limit"),
    ({"message": "invalid API key"}, "quota"), ({"code": 403}, "quota"), ({"code": "INSUFFICIENT_QUOTA"}, "quota"),
    ({"type": "refusal", "message": "model refused"}, None),
    ({"code": "invalid_tool_choice", "message": "403 is not an available tool"}, None),
    ({"code": "invalid_api_key", "status": 401, "message": "Per-minute rate limit exceeded"}, "quota"),
    ({"status": 403, "code": "rate_limit_exceeded", "message": "Per-minute rate limit exceeded"}, "quota"),
])
def test_error_normalisation(error, kind):
    assert classify_error(normalize_error(error)) == kind
    session = GrokSession({"model": "m"})
    done = session.decode(json.dumps({"type": "response.done", "response": {
        "id": "r", "status": "failed", "status_details": {"error": error}}}))
    assert classify_error(done["response"]["status_details"]["error"]) == kind


def test_errors_tied_to_requests_usage_and_malformed_call():
    async def run():
        session, socket, _, _ = await started()
        await session.send_audio(b"\0\0" * 2400)
        await session.request_response()
        socket.push(
            {"type": "input_audio_buffer.speech_started", "item_id": "a", "audio_start_ms": 300},
            {"type": "input_audio_buffer.speech_stopped", "item_id": "a", "audio_end_ms": 900},
            {"type": "error", "event_id": "dcx_rc1", "error": {"code": "model_refusal", "message": "no"}},
            {"type": "error", "error": {"code": "unsupported_event", "message": f"truncate refused {KEY}"}},
            {"type": "response.created", "response": {"id": "r1"}},
            {"type": "response.output_item.done", "response_id": "r1", "item": {
                "id": "fc1", "type": "function_call", "status": "completed", "name": "browser_click",
                "arguments": "{}"}},
            {"type": "response.done", "response": {"id": "r1", "status": "completed"},
             "usage": {"output_audio_seconds": 1.5, "billable_audio_seconds": 4.0}},
            {"type": "response.done", "response": {"status": "completed"}, "usage": {"output_audio_seconds": 0.5}},
            {"type": "response.done", "response": {"id": "r2", "status": "completed", "status_details": {
                "error": {"code": "internal_error", "message": "internal server error"}}}, "usage": {}},
            {"type": "error", "error": {"event_id": "dcx_x2", "code": "invalid_audio", "message": "rejected"}})
        got = await events(session, 11)
        got = [e for e in got if not isinstance(e, Notice)]
        start, stop, refusal, truncate, _, call, done, orphan, failed, append = got
        assert isinstance(start, SpeechStarted) and start.item_id == "grok-vad-1" and start.audio_ms == 300
        assert isinstance(stop, SpeechStopped) and stop.item_id == "grok-vad-1"
        assert refusal.refused == "response" and refusal.failure is None
        assert truncate.failure is None and KEY not in truncate.data["message"]
        assert isinstance(call, ToolCallEvent) and call.call.malformed == "missing function call_id"
        assert not call.call.answerable and call.call.response_id == "r1"
        assert isinstance(done, ResponseDone) and done.usage.seconds == {"output_audio_seconds": 1.5,
                                                                         "billable_audio_seconds": 4.0}
        assert done.usage.cost is None and done.failure is None
        assert isinstance(orphan, UsageUpdate)
        assert failed.status == "completed" and failed.failure.kind == "infra"
        assert append.failure.kind == "infra" and append.data["error_type"] == "api_error"
        usage = session.usage()
        assert usage.seconds["output_audio_seconds"] == 1.5 and usage.seconds["billable_audio_seconds"] == 4.0
        assert usage.seconds["unattributed_output_audio_seconds"] == 0.5 and not usage.complete
        with pytest.raises(SessionError) as exc:  # a failure seen in any frame is reported when closing
            await session.close()
        assert exc.value.where == "close"
    asyncio.run(run())


@pytest.mark.parametrize("frame,message", [(b"1234", "binary"), ("{not json", "invalid JSON"), ("[1]", "without a type")])
def test_invalid_frames_fail_setup(frame, message):
    async def run():
        socket = Socket()
        http = Http(socket)
        socket.push(frame)
        session = GrokSession({"model": "grok-voice-latest"}, http_session=lambda: http)
        with pytest.raises(SessionError, match=message):
            await asyncio.wait_for(session.start(config()), 2)
    asyncio.run(run())


def test_echo_must_confirm_transport_and_tools():
    async def run():
        socket = Socket()

        async def send_str(raw):
            frame = json.loads(raw)
            socket.sent.append(frame)
            socket.push({"type": "session.updated", "session": {**frame["session"], "model": "m"}})
        socket.send_str = send_str
        http = Http(socket)
        session = GrokSession({"model": "grok-voice-latest"}, http_session=lambda: http)
        with pytest.raises(SessionError, match="JSON input transport"):
            await session.start(config())
    asyncio.run(run())


def test_profile_validation_and_endpoint_warning():
    validate_profile({"protocol": "grok", "model": "m", "page": "instructions", "auth_header": "X-Key",
                      "auth_format": "{key}"})
    for bad in ({"protocol": "grok"}, {"protocol": "grok", "model": "m", "page": "elsewhere"},
                {"protocol": "grok", "model": "m", "endpoint": "https://x.example/v1"},
                {"protocol": "grok", "model": "m", "gateway": "other"}):
        with pytest.raises(ValueError):
            validate_profile(bad)
    registry.validate_profile({"protocol": "grok", "model": "grok-voice-latest"})
    session = registry.create_session({"protocol": "grok", "model": "m", "endpoint": "wss://voice.example/v1/realtime",
                                       "auth_header": "X-Key", "auth_format": "{key}"})
    assert session.url == "wss://voice.example/v1/realtime?model=m" and session.warnings
    assert session.info.policy.malformed_call_limit == 1 and session.info.policy.late_failure_overrides_outcome
    assert not GrokSession({"model": "m"}).warnings
