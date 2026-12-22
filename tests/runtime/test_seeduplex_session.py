"""The Seeduplex session against a scripted server, its output strategy on a fake link, and the receipts of
transcript turns."""
import asyncio
import base64
import json
from types import SimpleNamespace

import pytest
from aiohttp import web

from duplexcua.agents import registry
from duplexcua.agents.realtime import seeduplex as SD
from duplexcua.api import (AudioEnd, AudioOut, InputTranscript, Observation, OutputTranscript, ProviderError,
                           ResponseDone, ResponseStarted, SessionConfig, SessionError, SpeechStarted, SpeechStopped,
                           ToolCallEvent, ToolResult, ToolSpec, UsageUpdate, text_block)
from duplexcua.runner.annotate import transcript_turn_receipts
from duplexcua.runner.events import AgentSpeech, Diagnostic, PlaybackEnded, PlaybackStarted, ResponseEnded
from duplexcua.runner.output.response import ResponseAudio

KEY = "seed-test-not-a-real-key"
TR = "conversation.item.input_audio_transcription."
USAGE = {"total_tokens": 110, "input_tokens": 100, "output_tokens": 10,
         "input_token_details": {"text_tokens": 100, "cached_tokens": 40},
         "output_token_details": {"audio_tokens": 10}}


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv(SD.KEY_ENV, KEY)


def config():
    return SessionConfig(instructions="Be brief.", tools=(ToolSpec("browser_click", "Click", {
        "$schema": "x", "type": "object"}),), initial_observation=Observation("obs0001", (text_block("start page"),)))


class Server:
    def __init__(self, script, created=None, status=None):
        self.script, self.created, self.status = script, created, status
        self.received, self.key, self.ws = [], None, None

    async def handler(self, request):
        self.key = request.headers.get("X-Api-Key")
        if self.status:
            return web.Response(status=self.status, text=f"refused {KEY}")
        self.ws = web.WebSocketResponse(max_msg_size=0)
        await self.ws.prepare(request)
        async for msg in self.ws:
            e = json.loads(msg.data)
            self.received.append(e)
            if e["type"] == "session.create":
                await self.send(self.created or {"type": "session.created", "session": {"id": "s1"}})
            elif e["type"] == "session.close":
                await self.send({"type": "response.done", "response": {"usage": USAGE}})
                await self.send({"type": "session.closed"})
            else:
                await self.script(self, e)
        return self.ws

    async def send(self, e):
        await self.ws.send_str(json.dumps(e))

    def sent(self, kind):
        return [e for e in self.received if e["type"] == kind]


async def serve(server):
    app = web.Application()
    app.router.add_get("/dialogue", server.handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return f"ws://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/dialogue", runner.cleanup


async def collect(session, until):
    events = []
    async for ev in session.events():
        events.append(ev)
        if until(ev):
            break
    return events


def test_session_frames_events_and_close():
    async def script(s, e):
        if e["type"] == "input_audio_buffer.append" and any(base64.b64decode(e["audio"])):
            ids = {"response_id": "r1", "question_id": "u1"}
            await s.send({"type": TR + "started", "item_id": "u1", "round_id": 1})
            await s.send({"type": TR + "completed", "item_id": "u1", "text": f"hello {KEY}"})
            await s.send({"type": "response.function_call_arguments.done",
                          "items": [{"call_id": "c0", "name": "browser_click", "arguments": "{}"}]})
            await s.send({"type": "response.output_text.delta", "delta": "On ", **ids})
            await s.send({"type": "response.output_text.delta", "delta": "it.", **ids})
            await s.send({"type": "response.output_audio.started", **ids})
            await s.send({"type": "response.output_audio.delta", "delta": base64.b64encode(b"\x01\x00" * 240).decode()})
            await s.send({"type": "response.function_call_arguments.done", "items": [
                {"call_id": "c1", "name": "browser_click", "arguments": "{\"target\": \"e1\"}"},
                {"call_id": "c2", "name": "browser_click", "arguments": "{bad"},
                {"name": "browser_click", "arguments": "{}"}]})
            await s.send({"type": "response.done", "response": {"usage": USAGE}})
            await s.send({"type": "response.done", "response": {"usage": USAGE}})

    async def main():
        server = Server(script)
        url, cleanup = await serve(server)
        session = SD.SeeduplexSession({"model": "1.2.6.1", "endpoint": url})
        try:
            record = await session.start(config())
            await asyncio.sleep(0.07)  # the session streams silence by itself until the first frame
            await session.send_audio(b"\x01\x00" * 320)
            events = await collect(session, lambda ev: isinstance(ev, UsageUpdate))
            assert await session.tool_result(ToolResult("c1", (text_block(f"done {KEY}"),))) == "sent"
            usage = await session.close()
        finally:
            await cleanup()
        return server, session, record, events, usage

    server, session, record, events, usage = asyncio.run(main())
    create = server.sent("session.create")[0]
    assert server.key == KEY and create["extension"] == SD.EXTENSION
    assert create["session"]["instructions"] == "Be brief." + SD.PAGE_SEPARATOR + "start page"
    assert create["session"]["tools"] == [{"type": "function", "name": "browser_click", "description": "Click",
                                           "parameters": {"type": "object"}}]
    assert create["session"]["audio"]["output"]["voice"] == SD.DEFAULT_VOICE
    assert record.tools == ("browser_click",) and record.notes["start_observation_channel"] == "instructions"
    appends = server.sent("input_audio_buffer.append")
    assert len(appends) >= 3 and not any(base64.b64decode(appends[0]["audio"]))
    assert len(base64.b64decode(appends[0]["audio"])) == 640 and any(base64.b64decode(appends[-1]["audio"]))
    kinds = [type(ev) for ev in events]
    assert kinds[:4] == [SpeechStarted, InputTranscript, SpeechStopped, InputTranscript]
    assert events[3].text == "hello ***" and events[3].extra == {"turn": "completed", "lag_s": SD.TRANSCRIPT_LAG_S}
    # calls with no spoken response open are a response of their own
    assert (events[4].response_id, events[4].kind) == ("dcx_call001", "tools")
    assert isinstance(events[5], ToolCallEvent) and events[5].call.response_id == "dcx_call001"
    assert isinstance(events[6], ResponseDone) and events[6].response_id == "dcx_call001"
    # the spoken response starts at its first event and takes the turn
    assert isinstance(events[7], ResponseStarted) and events[7].response_id == "r1"
    assert isinstance(events[8], SpeechStopped) and events[8].item_id == "u1"
    audio = next(ev for ev in events if isinstance(ev, AudioOut))
    assert (audio.response_id, len(audio.pcm), audio.sample_rate) == ("r1", 480, 24000)
    calls = [ev.call for ev in events if isinstance(ev, ToolCallEvent)][1:]
    assert [c.response_id for c in calls] == ["r1"] * 3
    assert [(c.malformed, c.answerable) for c in calls] == [
        (None, True), (SD.MALFORMED_CALL, True), (SD.MALFORMED_CALL, False)]
    done = next(ev for ev in events if isinstance(ev, ResponseDone) and ev.response_id == "r1")
    assert done.status == "completed" and done.interrupted_if_buffered and done.usage.raw == USAGE
    final = events[events.index(done) + 1]
    assert isinstance(final, OutputTranscript) and final.final and final.text == "On it."
    assert isinstance(events[-1], UsageUpdate)  # a response.done with no spoken response open
    item = server.sent("conversation.item.create")[0]["items"][0]
    assert item == {"call_id": "c1", "role": "tool", "content": [{"type": "input_text", "text": "done ***"}]}
    assert server.sent("session.close") and usage.complete
    assert usage.tokens["total_tokens"] == 330 and usage.tokens["cached_tokens"] == 120
    assert session.connection_seconds() == usage.seconds["connection"]


def test_audio_end_and_text_done_give_the_transcript_before_the_response_ends():
    async def script(s, e):
        ids = {"response_id": "r1", "question_id": None}
        await s.send({"type": "response.output_text.done", "text": "Final text.", **ids})
        await s.send({"type": "response.output_audio.done", **ids})
        await s.send({"type": "response.done", "response": {"status": "canceled", "usage": USAGE}})
        await s.send({"type": "error", "error": {"type": "refusal", "message": "model refused"}})

    async def main():
        server = Server(script)
        url, cleanup = await serve(server)
        session = SD.SeeduplexSession({"model": "1.2.6.1", "endpoint": url})
        try:
            await session.start(config())
            await session.send_audio(b"\x00\x00" * 320)
            return await collect(session, lambda ev: isinstance(ev, ProviderError))
        finally:
            await session.close()
            await cleanup()

    events = asyncio.run(main())
    kinds = [type(ev) for ev in events]
    assert kinds == [ResponseStarted, AudioEnd, OutputTranscript, ResponseDone, ProviderError]
    assert events[2].text == "Final text." and events[3].status == "cancelled"
    assert not events[3].interrupted_if_buffered
    assert events[4].error.kind == "refusal" and events[4].failure is None and events[4].data["outcome"] == "error"


@pytest.mark.parametrize("created,status,kind", [
    ({"type": "error", "error": {"code": "403", "message": "forbidden"}}, None, "quota"),
    ({"type": "error", "error": {"code": "429", "message": "slow down"}}, None, "rate_limit"),
    ({"type": "session.closed"}, None, "infra"), (None, 401, "quota"), (None, 429, "rate_limit"), (None, 500, "infra")])
def test_setup_failures(created, status, kind):
    async def main():
        server = Server(None, created, status)
        url, cleanup = await serve(server)
        session = SD.SeeduplexSession({"model": "1.2.6.1", "endpoint": url})
        try:
            with pytest.raises(SessionError) as exc:
                await session.start(config())
            return exc.value
        finally:
            await session.close()
            await cleanup()

    exc = asyncio.run(main())
    assert exc.kind == kind and KEY not in str(exc)
    assert (kind == "rate_limit") == ("rate_limit" in exc.details)


@pytest.mark.parametrize("envelope,where,kind", [
    ({"usage": {}}, "response.done", None), ({"status": "completed", "usage": {}}, "response.done", None),
    ({"status": "cancelled", "status_details": {"reason": "turn_detected"}}, "response.done", None),
    ({"status": "failed", "status_details": {"error": {"code": "content_policy"}}}, "response.done", "model"),
    ({"status": "refused"}, "response.done", "model"), ({"status": "weird"}, "response.done", "infra"),
    ({"status": "failed", "error": {"message": "internal error"}}, "response.done", "infra"),
    ({"status": "failed", "error": {"message": "rate limit reached"}}, "response.done", "rate_limit"),
    ({"type": "error", "error": {"code": 401}}, "error", "quota"),
    ({"type": "error", "error": {"message": "api key balance"}}, "error", "quota"),
    ({"type": "error", "error": {"type": "refusal"}}, "setup", "infra"),
    ({"type": "error", "code": 45000000, "message": "unknown event"}, "error", "infra")])
def test_classify_terminal(envelope, where, kind):
    got, limit = SD.classify_terminal(envelope, where)
    assert got == kind and (limit is not None) == (kind == "rate_limit")


def test_profile_and_registry():
    registry.validate_profile({"protocol": "seeduplex", "model": "1.2.6.1"})
    with pytest.raises(ValueError):
        registry.validate_profile({"protocol": "seeduplex", "model": "m", "voice": "x"})
    session = registry.create_session({"protocol": "seeduplex", "model": "1.2.6.1"})
    assert session.url == SD.OFFICIAL_URL and not session.warnings and session.info.policy.connection_budget
    other = SD.SeeduplexSession({"model": "m", "endpoint": "wss://speech.example/dialogue",
                                 "auth_header": "Authorization", "auth_format": "Bearer {key}"})
    assert other.warnings and other._auth["auth_header"] == "Authorization"


# ------------------------------------------------------------------------------------------- output strategy
class Host:
    """A link reduced to what the strategy uses, on a clock the test sets."""

    rate, tick_s = 24000, 0.01

    def __init__(self):
        self.t, self.events, self.ended = 0.0, [], []
        self.clock = SimpleNamespace(raw=lambda: self.t, now=lambda: round(self.t, 3))

    def emit(self, event):
        self.events.append(event)

    def response_seq(self, response_id):
        return 7

    def end_response(self, response_id, *, status, **kw):
        self.ended.append((response_id, status))

    def of(self, kind):
        return [e for e in self.events if isinstance(e, kind)]


def feed(strategy, host, t, ev):
    host.t = t
    strategy.tick(t)
    return asyncio.run(strategy.on_event(ev))


def pcm(seconds):
    return b"\x01\x00" * int(seconds * 24000)


def test_strategy_plays_to_exhaustion_and_reopens_after_an_underrun():
    host = Host()
    s = ResponseAudio(host)
    assert feed(s, host, 1.0, ResponseStarted(0, response_id="r1")) is False
    feed(s, host, 1.0, AudioOut(0, response_id="r1", pcm=pcm(0.5)))
    feed(s, host, 1.01, OutputTranscript(0, response_id="r1", text="Hello ", final=False))
    feed(s, host, 2.0, AudioOut(0, response_id="r1", pcm=pcm(0.25)))  # the first item played out at 1.51
    assert s.response_status(ResponseDone(0, response_id="r1", status="completed",
                                          interrupted_if_buffered=False)) == "completed"
    s.response_ended(ResponseDone(0, response_id="r1"), "completed")
    feed(s, host, 2.0, OutputTranscript(0, response_id="r1", text="Hello there.", final=True))
    host.t = 3.0
    s.tick(3.0)
    assert [(e.item_id, e.t) for e in host.of(PlaybackStarted)] == [("r1", 1.01), ("r1/pcm/2", 2.0)]
    ends = host.of(PlaybackEnded)
    assert [(e.item_id, e.t, e.reason, e.played_ms) for e in ends] == [
        ("r1", 1.51, "finished", 500), ("r1/pcm/2", 2.25, "finished", 250)]
    speech = host.of(AgentSpeech)[0]
    assert (speech.item_id, speech.audio_start_t, speech.duration_s, speech.status) == ("r1/pcm/2", 1.01, 0.75,
                                                                                         "completed")


@pytest.mark.parametrize("status,flag,cut", [("completed", True, "local_inference"), ("cancelled", False, "server"),
                                             ("completed", False, None)])
def test_strategy_cuts_buffered_audio_at_the_response_end(status, flag, cut):
    host = Host()
    s = ResponseAudio(host)
    feed(s, host, 1.0, ResponseStarted(0, response_id="r1"))
    feed(s, host, 1.0, AudioOut(0, response_id="r1", pcm=pcm(4.0)))
    s.tick(1.01)  # an idle player starts on a playback tick
    host.t = 2.0
    s.tick(2.0)
    done = ResponseDone(0, response_id="r1", status=status, interrupted_if_buffered=flag)
    final = s.response_status(done)
    s.response_ended(done, final)
    feed(s, host, 2.0, OutputTranscript(0, response_id="r1", text="A long answer.", final=True))
    ends = host.of(PlaybackEnded)
    if cut is None:
        assert final == "completed" and not ends and s.player.playing
    else:
        assert final == "cancelled" and not s.player.playing
        assert (ends[0].reason, ends[0].cause, ends[0].extra, ends[0].played_ms) == (
            "interrupted", "response_done", {"cut_source": cut}, 990)
    assert host.of(AgentSpeech)[0].status == final and host.of(AgentSpeech)[0].audio_start_t == 1.01


def test_strategy_reports_unplayed_speech_and_seals_at_the_end():
    host = Host()
    s = ResponseAudio(host)
    feed(s, host, 1.0, ResponseStarted(0, response_id="r1"))
    feed(s, host, 1.0, AudioOut(0, response_id="r1", pcm=pcm(2.0)))
    s.tick(1.01)
    feed(s, host, 1.2, ResponseStarted(0, response_id="r2"))
    feed(s, host, 1.2, AudioOut(0, response_id="r2", pcm=pcm(1.0)))
    feed(s, host, 1.2, OutputTranscript(0, response_id="r2", text="Queued.", final=True))  # waits for its playback
    done = ResponseDone(0, response_id="r2", status="cancelled")
    s.response_ended(done, s.response_status(done))  # cut before it started: dropped, never heard
    assert [d.name for d in host.of(Diagnostic)] == ["audio_item_dropped"]
    assert [(e.response_id, e.played) for e in host.of(AgentSpeech)] == [("r2", False)]
    feed(s, host, 1.5, OutputTranscript(0, response_id="r1", text="Still ", final=False))
    host.t = 2.0
    s.freeze(2.0)
    end = host.of(PlaybackEnded)[0]
    assert (end.reason, end.extra, end.played_ms) == ("episode_end", {"cut_source": "local"}, 990)
    assert host.ended == [("r1", "incomplete")]
    last = host.of(AgentSpeech)[-1]
    assert (last.response_id, last.text, last.status, last.audio_start_t) == ("r1", "Still ", "incomplete", 1.01)


def test_response_end_event_type_is_untouched_for_calls_only_responses():
    host = Host()
    s = ResponseAudio(host)
    feed(s, host, 1.0, ResponseStarted(0, response_id="dcx_call001", kind="tools"))
    assert s.response_status(ResponseDone(0, response_id="dcx_call001", status="completed")) == "completed"
    assert not host.events and ResponseEnded  # nothing is reported by the strategy itself


# ------------------------------------------------------------------------------------------- receipts
def test_transcript_turn_receipts():
    def turn(t, item, phase):
        return {"t": t, "kind": "input_transcript", "item_id": item, "turn": phase, "lag_s": 0.85}

    events = [
        {"t": 0.3, "kind": "utterance_start", "utt_id": "open0", "clip_start_t": 0.0, "speech_onset_s": 0.3,
         "scheduled_t": 0.0, "duration_s": 2.0},
        turn(1.2, "a", "started"),
        {"t": 2.0, "kind": "utterance_end", "utt_id": "open0", "scheduled_t": 2.0},
        turn(2.4, "a", "completed"),  # [0.35, 1.55) overlaps open0
        {"t": 5.0, "kind": "utterance_start", "utt_id": "e1", "clip_start_t": 5.0, "speech_onset_s": 0.0,
         "scheduled_t": 5.0, "duration_s": 3.0},
        turn(6.0, "b", "started"), turn(7.0, "b", "completed"),  # [5.15, 6.15)
        turn(8.0, "c", "started"),  # never completed: e1 is not received in full
        {"t": 9.0, "kind": "input_transcript", "item_id": "x", "text": "other shape"}]
    assert transcript_turn_receipts(events) == {
        3: {"first": ["open0"], "complete": ["open0"]}, 6: {"first": ["e1"], "complete": []}}
