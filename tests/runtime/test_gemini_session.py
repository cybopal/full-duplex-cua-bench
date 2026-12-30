"""Gemini Live: the session against an in-memory socket, and the turn output strategy on a stepped clock."""
from __future__ import annotations

import asyncio
import base64
import json
from types import SimpleNamespace

import pytest
from aiohttp import WSMsgType

from duplexcua.agents import registry
from duplexcua.agents.realtime import gemini as G
from duplexcua.api import (AudioOut, InputTranscript, Observation, OutputInterrupted, OutputTranscript, ProviderError,
                           ResponseDone, ResponseStarted, SessionConfig, SessionError, SpeechStarted, SpeechStopped,
                           ToolCallCancelled, ToolCallEvent, ToolResult, ToolSpec, text_block)
from duplexcua.runner.annotate import input_receipts
from duplexcua.runner.output.turn import TurnSpeech

KEY = "fake-key-used-only-in-offline-test"
TOOLS = (ToolSpec("browser_snapshot", "Read", {"type": "object", "properties": {}}),
         ToolSpec("browser_click", "Click", {"$schema": "x", "type": "object", "additionalProperties": False,
                                             "properties": {"target": {"type": "string"},
                                                            "keys": {"type": "array", "items": {"type": "string"}}},
                                             "required": ["target"]}))
PCM_1S = base64.b64encode(bytes(48000)).decode()


class Socket:
    """An in-memory WebSocket: ``rx`` holds what the server sends, ``sent`` what the client sent."""

    def __init__(self):
        self.rx: asyncio.Queue = asyncio.Queue()
        self.sent, self.headers, self.url = [], None, None
        self.closed, self.close_code, self.reply_reason = False, None, ""
        self.close_frames = 0

    def push(self, event):
        self.rx.put_nowait(json.dumps(event).encode())

    async def ws_connect(self, url, *, headers, **kwargs):
        assert kwargs["autoclose"] is False and kwargs["max_msg_size"] == 0
        self.url, self.headers = url, headers
        return self

    async def send_str(self, data):
        self.sent.append(json.loads(data))

    async def receive(self):
        if self.closed:
            return SimpleNamespace(type=WSMsgType.CLOSED, data=None, extra=None)
        data = await self.rx.get()
        if isinstance(data, (bytes, str)):
            return SimpleNamespace(type=WSMsgType.BINARY if isinstance(data, bytes) else WSMsgType.TEXT, data=data,
                                   extra="")
        if data.type == WSMsgType.CLOSE:
            self.close_code = data.data
        return data

    def exception(self):
        return None

    async def send_frame(self, data, kind):
        assert kind == WSMsgType.CLOSE and int.from_bytes(data, "big") == 1000
        self.close_frames += 1
        self.rx.put_nowait(SimpleNamespace(type=WSMsgType.CLOSE, data=1000, extra=self.reply_reason))

    async def close(self, *, code=1000):
        self.closed = True


def session_for(socket, **profile):
    return G.GeminiLiveSession({"model": "gemini-4-live", **profile}, http_session=lambda: socket)


def config(page="### Snapshot\n- button"):
    return SessionConfig("Be helpful.", TOOLS, Observation("obs0001", (text_block(page),)) if page else None)


async def started(socket, **profile):
    socket.push({"setupComplete": {}})
    session = session_for(socket, **profile)
    record = await session.start(config())
    return session, record


@pytest.fixture(autouse=True)
def key(monkeypatch):
    monkeypatch.setenv(G.KEY_ENV, KEY)


def test_profile_and_registry():
    registry.validate_profile({"protocol": "gemini_live", "model": "gemini-4-live"})
    registry.validate_profile({"protocol": "gemini_live", "model": "m", "endpoint": "wss://host.example/ws/x",
                               "page": "system_instruction", "auth_header": "Authorization"})
    for bad in ({"protocol": "gemini_live"}, {"protocol": "gemini_live", "model": "m", "page": "elsewhere"},
                {"protocol": "gemini_live", "model": "m", "endpoint": "https://host.example"},
                {"protocol": "gemini_live", "model": "m", "gateway": "official"}):
        with pytest.raises(ValueError):
            registry.validate_profile(bad)
    assert registry.create_session({"protocol": "gemini_live", "model": "m"}).info.policy.idle_reset_at == "execution"


def test_declaration_schema():
    snapshot, click = (G.declaration(t) for t in TOOLS)
    assert snapshot == {"name": "browser_snapshot", "description": "Read"}
    assert click["parameters"] == {"type": "OBJECT", "required": ["target"], "properties": {
        "target": {"type": "STRING"}, "keys": {"type": "ARRAY", "items": {"type": "STRING"}}}}


@pytest.mark.parametrize("error,kind", [
    ({"code": 400, "status": "INVALID_ARGUMENT", "message": "API key not valid"}, "quota"),
    ({"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "check your plan and billing details"}, "rate_limit"),
    ({"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "daily quota exhausted"}, "quota"),
    ({"code": 400, "status": "INVALID_ARGUMENT", "message": "unknown", "details": [{"reason": "API_KEY_INVALID"}]},
     "quota"),
    ({"code": 403, "status": "PERMISSION_DENIED", "message": "daily quota",
      "details": [{"reason": "RATE_LIMIT_EXCEEDED"}]}, "rate_limit"),
    ({"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "x",
      "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProject"}]}]}, "quota"),
    ({"code": 500, "status": "INTERNAL", "message": "boom"}, "infra"),
])
def test_setup_error_classification(error, kind):
    async def run():
        socket = Socket()
        socket.push({"error": {**error, "message": error["message"] + " " + KEY}})
        with pytest.raises(SessionError) as err:
            await session_for(socket).start(config())
        assert err.value.kind == kind and KEY not in str(err.value)
        assert bool(err.value.details.get("rate_limit")) == (kind == "rate_limit")
    asyncio.run(run())


def test_missing_key_and_handshake_failure(monkeypatch):
    async def run():
        class Refusing(Socket):
            async def ws_connect(self, url, **kwargs):
                exc = RuntimeError("403, message='Invalid response status'")
                exc.status = 403
                raise exc

        with pytest.raises(SessionError) as err:
            await session_for(Refusing()).start(config())
        assert err.value.kind == "quota" and err.value.where == "connect"
        monkeypatch.delenv(G.KEY_ENV)
        with pytest.raises(SessionError) as err:
            await session_for(Socket()).start(config())
        assert err.value.kind == "quota"
    asyncio.run(run())


@pytest.mark.parametrize("page", G.PAGE_CHANNELS)
def test_setup_frames(page):
    async def run():
        socket = Socket()
        session, record = await started(socket, page=page)
        setup = socket.sent[0]["setup"]
        assert socket.headers == {"x-goog-api-key": KEY} and socket.url == G.OFFICIAL_URL
        assert setup["model"] == "models/gemini-4-live"
        assert setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Aoede"
        assert [t["name"] for t in setup["tools"][0]["functionDeclarations"]] == ["browser_snapshot", "browser_click"]
        text = setup["systemInstruction"]["parts"][0]["text"]
        if page == "client_content":
            assert text == "Be helpful." and socket.sent[1] == {"clientContent": {
                "turns": [{"role": "user", "parts": [{"text": "### Snapshot\n- button"}]}], "turnComplete": False}}
        else:
            assert text == "Be helpful.\n\n### Snapshot\n- button" and len(socket.sent) == 1
        assert record.notes["start_page_channel"] == page and record.tools == ("browser_snapshot", "browser_click")
        await session.send_audio(bytes(640))
        assert socket.sent[-1]["realtimeInput"]["audio"] == {"mimeType": "audio/pcm;rate=16000",
                                                              "data": base64.b64encode(bytes(640)).decode()}
    asyncio.run(run())


def decode(session, event):
    return session._decode(session._record_frame(json.dumps(event)))


def audio(seconds=1):
    return {"inlineData": {"mimeType": "audio/pcm", "data": base64.b64encode(bytes(int(48000 * seconds))).decode()}}


def test_turn_lifecycle_and_usage():
    async def run():
        session, _ = await started(Socket())
        out = decode(session, {"voiceActivity": {"type": "ACTIVITY_START", "audioOffset": "0.560s"}})
        assert isinstance(out[0], SpeechStarted) and (out[0].item_id, out[0].audio_ms) == ("gemini-u1", 560)
        out = decode(session, {"serverContent": {"inputTranscription": {"text": "hello"}},
                               "voiceActivity": {"type": "ACTIVITY_END", "audioOffset": "8s"}})
        assert isinstance(out[0], SpeechStopped) and (out[0].item_id, out[0].audio_ms) == ("gemini-u1", 8000)
        assert isinstance(out[1], InputTranscript) and out[1].text == "hello"
        out = decode(session, {"serverContent": {"modelTurn": {"parts": [audio()]},
                                                 "outputTranscription": {"text": "Sure."}}})
        assert [type(e) for e in out] == [ResponseStarted, OutputTranscript, AudioOut]
        assert out[0].response_id == out[2].response_id == "gemini-r1" and len(out[2].pcm) == 48000
        assert decode(session, {"serverContent": {"generationComplete": True}}) == []
        usage = {"totalTokenCount": 12, "promptTokenCount": 10,
                 "promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 7}]}
        done, = decode(session, {"serverContent": {"turnComplete": True}, "usageMetadata": usage})
        assert isinstance(done, ResponseDone) and done.status == "completed" and done.usage.raw == usage
        assert decode(session, {"serverContent": {"outputTranscription": {"text": "x"}}})[0].response_id == "gemini-r2"
        assert session.usage().raw == {"totalTokenCount": 12, "promptTokenCount": 10,
                                       "promptTokensDetails": {"AUDIO": 7}}
    asyncio.run(run())


def test_interrupted_turn_drops_calls_and_ends_cancelled():
    async def run():
        session, _ = await started(Socket())
        decode(session, {"serverContent": {"modelTurn": {"parts": [audio()]}}})
        out = decode(session, {"serverContent": {"interrupted": True, "outputTranscription": {"text": " OK."}}})
        assert [type(e) for e in out] == [OutputTranscript, OutputInterrupted]
        out = decode(session, {"toolCall": {"functionCalls": [{"id": "c1", "name": "browser_click", "args": {}}]}})
        assert out == []  # calls of a turn the server cut are not issued
        done, started_next = decode(session, {"voiceActivity": {"type": "ACTIVITY_END", "audioOffset": "3s"},
                                              "serverContent": {"outputTranscription": {"text": "Next"}}})[:2]
        assert isinstance(done, ResponseDone) and (done.response_id, done.status) == ("gemini-r1", "cancelled")
        assert isinstance(started_next, ResponseStarted) and started_next.response_id == "gemini-r2"
        assert not session.usage().complete

    asyncio.run(run())


def test_batch_is_answered_in_one_frame_without_withdrawn_calls():
    async def run():
        socket = Socket()
        session, _ = await started(socket)
        out = decode(session, {"toolCall": {"functionCalls": [
            {"id": f"c{i}", "name": "browser_click", "args": {"target": f"e{i}"}} for i in (1, 2, 3)]}})
        calls = [e.call for e in out if isinstance(e, ToolCallEvent)]
        assert len({c.batch_id for c in calls}) == 1 and [c.response_id for c in calls] == ["gemini-r1"] * 3
        assert json.loads(calls[0].arguments) == {"target": "e1"}
        n = len(socket.sent)
        assert await session.tool_result(ToolResult("c1", (text_block("one " + KEY),))) == "held"
        cancelled = decode(session, {"toolCallCancellation": {"ids": ["c2", "c3", "nobody"]}})
        assert [e.call_id for e in cancelled if isinstance(e, ToolCallCancelled)] == ["c2", "c3"]
        assert decode(session, {"toolCallCancellation": {"ids": ["c2"]}}) == []
        assert len(socket.sent) == n  # c2 is running: the batch goes out when it returns
        assert await session.tool_result(ToolResult("c2", (text_block("two"),))) == "withdrawn"
        assert socket.sent[n:] == [{"toolResponse": {"functionResponses": [
            {"id": "c1", "name": "browser_click", "response": {"text": "one ***"}}]}}]
    asyncio.run(run())


@pytest.mark.parametrize("call,answerable", [
    ({"id": "c1", "name": "browser_click", "args": "text"}, True),
    ({"name": "browser_click", "args": {}}, False),
    ({"id": "c1", "name": "", "args": {}}, False),
    (None, False),
])
def test_malformed_calls(call, answerable):
    async def run():
        session, _ = await started(Socket())
        out = decode(session, {"toolCall": {"functionCalls": [call] if call else []}})
        issued = next(e.call for e in out if isinstance(e, ToolCallEvent))
        assert issued.malformed == G.MALFORMED_CALL and issued.answerable is answerable
    asyncio.run(run())


def test_duplicate_call_id_is_unanswerable():
    async def run():
        session, _ = await started(Socket())
        out = decode(session, {"toolCall": {"functionCalls": [{"id": "c1", "name": "a", "args": {}},
                                                              {"id": "c1", "name": "a", "args": {}}]}})
        first, second = (e.call for e in out if isinstance(e, ToolCallEvent))
        assert first.malformed is None and second.malformed and not second.answerable
    asyncio.run(run())


def test_bad_audio_is_a_provider_failure():
    async def run():
        session, _ = await started(Socket())
        for blob in ({"mimeType": "audio/ogg", "data": ""}, {"mimeType": "audio/pcm", "data": "@@"},
                     {"mimeType": "audio/pcm", "data": base64.b64encode(b"abc").decode()}):
            with pytest.raises(SessionError):
                decode(session, {"serverContent": {"modelTurn": {"parts": [{"inlineData": blob}]}}})
        with pytest.raises(SessionError):
            session._record_frame(b"{not json")
    asyncio.run(run())


def test_error_frame_and_peer_close_end_the_event_stream():
    async def run():
        socket = Socket()
        session, _ = await started(socket)
        socket.push({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "slow down " + KEY}})
        events = [e async for e in session.events()]
        assert isinstance(events[-1], ProviderError) and events[-1].failure.kind == "rate_limit"
        assert events[-1].data["error_type"] == "RESOURCE_EXHAUSTED" and KEY not in json.dumps(events[-1].data)

        socket = Socket()
        session, _ = await started(socket)
        socket.rx.put_nowait(SimpleNamespace(type=WSMsgType.CLOSE, data=1008, extra="policy " + KEY))
        with pytest.raises(SessionError) as err:
            [e async for e in session.events()]
        assert err.value.kind == "infra" and "1008" in str(err.value) and KEY not in str(err.value)
    asyncio.run(run())


def test_close_reads_late_usage_and_masks_resumption_handles():
    async def run():
        socket = Socket()
        frames = []
        socket.push({"setupComplete": {}})
        session = G.GeminiLiveSession({"model": "m"}, http_session=lambda: socket,
                                      frame_log=SimpleNamespace(write=lambda d, f: frames.append((d, f))))
        await session.start(config())
        decode(session, {"sessionResumptionUpdate": {"newHandle": "secret", "resumable": True}})
        decode(session, {"serverContent": {"outputTranscription": {"text": "hi"}}})
        socket.push({"serverContent": {"turnComplete": True}, "usageMetadata": {"totalTokenCount": 5}})
        usage = await session.close()
        assert socket.close_frames == 1 and socket.closed and session.close_code == 1000
        assert usage.tokens == {"totalTokenCount": 5} and usage.complete
        assert "secret" not in json.dumps([f for _, f in frames]) and session.connection_seconds() is not None
    asyncio.run(run())


# ------------------------------------------------------------------------------------------- output strategy
class Host:
    rate, tick_s = 24000, 0.01

    def __init__(self):
        self.t, self.events, self.ended = 0.0, [], []
        self.clock = SimpleNamespace(raw=lambda: self.t, now=lambda: round(self.t, 3))

    def emit(self, event):
        self.events.append(event)

    def response_seq(self, response_id):
        return 3

    def end_response(self, response_id, *, status, **kwargs):
        self.ended.append((response_id, status))

    def kinds(self, kind):
        return [(e.t, e.trace()[1]) for e in self.events if e.trace() and e.trace()[0].endswith(kind)]


async def feed(strategy, *events):
    for ev in events:
        if not await strategy.on_event(ev) and isinstance(ev, ResponseDone):
            strategy.response_ended(ev, ev.status)


def pcm(seconds):
    return bytes(int(48000 * seconds))


@pytest.mark.parametrize("complete_after_drain", [False, True])
def test_underrun_then_full_playback(complete_after_drain):
    async def run():
        host = Host()
        strategy = TurnSpeech(host)
        host.t = 29.5
        await feed(strategy, ResponseStarted(0, response_id="r1"), AudioOut(0, response_id="r1", pcm=pcm(1)),
                   OutputTranscript(0, response_id="r1", text="first", final=False))
        host.t += 4  # the buffer ran dry for three seconds inside the turn
        await feed(strategy, AudioOut(0, response_id="r1", pcm=pcm(1)))
        if complete_after_drain:
            host.t += 2
            strategy.tick(host.t)
        assert not host.kinds("agent_speech") and not host.kinds("agent_speech_played")
        await feed(strategy, OutputTranscript(0, response_id="r1", text="second", final=False),
                   ResponseDone(0, response_id="r1", status="completed"))
        host.t += 1
        strategy.tick(host.t)
        starts, ends = host.kinds("agent_audio_start"), host.kinds("agent_audio_end")
        (speech_t, speech), = host.kinds("agent_speech")
        (_, played), = host.kinds("agent_speech_played")
        assert speech_t == speech["audio_start_t"] == starts[0][0] == 29.5
        assert starts[1][0] - ends[0][0] == 3 and starts[1][1]["item_id"] != starts[0][1]["item_id"]
        assert [e["played_ms"] for _, e in ends] == [1000, 1000]
        assert speech["duration_s"] == 2 and played["played_ms"] == 2000 and speech["seq"] == 3
        assert speech["item_id"] == played["item_id"] == "r1"
        assert speech["text"] == played["played_text"] == "firstsecond"
        assert speech["finalized_t"] >= ends[1][0]
    asyncio.run(run())


@pytest.mark.parametrize("boundary,received_s", [
    ("at_onset", 2), ("interrupted", 2), ("drained_then_interrupted", 2), ("underrun_then_cut", 3), ("episode_end", 1)])
def test_cut_turn_transcript_and_played_evidence(boundary, received_s):
    async def run():
        host = Host()
        strategy = TurnSpeech(host)
        host.t = 13
        transcript = "Let me check. The answer is 42."
        await feed(strategy, ResponseStarted(0, response_id="r1"), AudioOut(0, response_id="r1", pcm=pcm(1)),
                   OutputTranscript(0, response_id="r1", text=transcript, final=False))
        if boundary in ("drained_then_interrupted", "underrun_then_cut"):
            host.t += 2
            strategy.tick(host.t)
            if boundary == "underrun_then_cut":
                await feed(strategy, AudioOut(0, response_id="r1", pcm=pcm(1)))
        host.t += 0 if boundary == "at_onset" else 0.25
        if boundary == "episode_end":
            strategy.freeze(host.t)
            assert host.ended == [("r1", "episode_end")]
        else:
            await feed(strategy, OutputTranscript(0, response_id="r1", text=" OK.", final=False),
                       OutputInterrupted(0, response_id="r1"),
                       OutputTranscript(0, response_id="r1", text=" Done.", final=False),
                       AudioOut(0, response_id="r1", pcm=pcm(1)),
                       ResponseDone(0, response_id="r1", status="cancelled"))
            transcript += " OK. Done."
        (speech_t, speech), = host.kinds("agent_speech")
        assert speech["text"] == ("" if boundary == "episode_end" else transcript)
        assert speech["duration_s"] == received_s  # audio after the cut counts as received, never as queued
        assert len(host.kinds("agent_audio_start")) == (2 if boundary == "underrun_then_cut" else 1)
        assert speech_t == speech["audio_start_t"] == 13
        assert not host.kinds("agent_speech_played")
    asyncio.run(run())


def test_cut_drops_a_queued_turn_whose_generation_ended():
    async def run():
        host = Host()
        strategy = TurnSpeech(host)
        host.t = 13.0
        await feed(strategy, AudioOut(0, response_id="r1", pcm=pcm(1)),
                   OutputTranscript(0, response_id="r1", text="abcdefghij", final=False),
                   ResponseDone(0, response_id="r1", status="completed"))
        host.t = 13.2
        await feed(strategy, AudioOut(0, response_id="r2", pcm=pcm(0.5)),
                   OutputTranscript(0, response_id="r2", text="later", final=False),
                   ResponseDone(0, response_id="r2", status="completed"))
        host.t = 13.5
        await feed(strategy, OutputInterrupted(0, response_id=None))
        strategy.tick(15.0)
        assert not strategy.player.playing
        assert [e["response_id"] for _, e in host.kinds("agent_audio_start")] == ["r1"]
        assert host.kinds("audio_truncate")[0][1]["estimated_text_prefix"] == "abcde"
        assert host.kinds("audio_item_dropped")[0][1]["item_id"] == "r2-1"
        assert host.kinds("agent_speech_unplayed")[0][1]["text"] == "later"
        assert not host.kinds("agent_speech_played")
    asyncio.run(run())


def test_text_without_audio_is_unplayed_speech():
    async def run():
        host = Host()
        strategy = TurnSpeech(host)
        await feed(strategy, OutputTranscript(0, response_id="r1", text="only text", final=False),
                   ResponseDone(0, response_id="r1", status="completed"))
        (_, unplayed), = host.kinds("agent_speech_unplayed")
        assert unplayed["text"] == "only text" and unplayed["duration_s"] == 0 and unplayed["status"] == "completed"
    asyncio.run(run())


# ------------------------------------------------------------------------------------------- receipts
def test_receipts_need_usable_offsets_and_a_later_end():
    def trace(start_ms, end_ms):
        return [{"t": 0.0, "kind": "utterance_start", "utt_id": "open0", "clip_start_t": 0.0, "speech_onset_s": 0.5,
                 "scheduled_t": 0.0, "duration_s": 3.0},
                {"t": 0.9, "kind": "vad_speech_started", "item_id": "gemini-u1", "audio_start_ms": start_ms,
                 "utt_ids": ["open0"]},
                {"t": 3.0, "kind": "utterance_end", "utt_id": "open0", "scheduled_t": 3.0},
                {"t": 3.5, "kind": "vad_speech_stopped", "item_id": "gemini-u1", "audio_end_ms": end_ms}]

    assert input_receipts(trace(560, 3200), strict_offsets=True) == {3: {"first": ["open0"], "complete": ["open0"]}}
    assert input_receipts(trace(None, 3200), strict_offsets=True) == {}  # no offset: no segment
    assert input_receipts(trace(560, None), strict_offsets=True) == {}  # an end without offset delivers nothing
    assert input_receipts(trace(560, 560), strict_offsets=True) == {}  # nor one that is not later
    assert input_receipts(trace(None, 3200)) == {3: {"first": ["open0"], "complete": ["open0"]}}


def test_depleted_prepaid_credits_are_the_accounts_failure():
    from duplexcua.agents.realtime.gemini import classify_failure

    failure = classify_failure("setup", 1011, "socket_closed", "Your prepayment credits are depleted. Please go "
                               "to AI Studio at https://aistudio.google.com/projects to manage your project")
    assert failure.kind == "quota"


def test_a_reached_spending_cap_is_the_accounts_failure():
    from duplexcua.agents.realtime.gemini import classify_failure

    failure = classify_failure("setup", 1011, "socket_closed", "Your project has exceeded its monthly spending "
                               "cap. Please go to AI Studio at https://aistudio.google.com/spend to manage it")
    assert failure.kind == "quota"
