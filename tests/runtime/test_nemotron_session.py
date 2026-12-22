"""The Nemotron voice chat session and its output strategy: response segmentation, transcript settlement,
prompt truncation, speech positions, and playback records."""
from __future__ import annotations

import asyncio
import base64
import json

import pytest
from aiohttp import web

from duplexcua.agents import registry
from duplexcua.agents.realtime import nemotron as N
from duplexcua.api import (AudioEnd, AudioOut, Observation, ObservationPolicy, OutputTranscript, ProviderError,
                           SessionConfig, SessionError, SpeechStarted, SpeechStopped, ToolResult, ToolSpec, text_block)
from duplexcua.runner.events import AgentSpeech, PlaybackEnded, PlaybackStarted, ResponseEnded
from duplexcua.runner.output.segment import SegmentedSpeech

VOICED = base64.b64encode(b"\xd0\x07" * 1920).decode()
SILENT = base64.b64encode(bytes(3840)).decode()
PROFILE = {"model": "nemotron-voicechat", "endpoint": "ws://nim.example:9000/v1/realtime"}
TOOLS = (ToolSpec("browser_click", "Click an element", {"$schema": "x", "type": "object", "properties": {}}),)


def session(**kwargs):
    return N.NemotronSession(PROFILE, **kwargs)


def config(page="### Page\n- Page URL: http://a\n### Snapshot\n- button “Save”", instructions="Be brief."):
    return SessionConfig(instructions, TOOLS, Observation("obs0001", (text_block("Note. " + page),)),
                         ObservationPolicy())


def feed(s, *events):
    out = []
    for ev in events:
        out += s._decode(ev)
    return out


def audio(delta):
    return {"type": "response.output_audio.delta", "delta": delta}


def text(delta):
    return {"type": "response.output_audio_transcript.delta", "delta": delta}


def final(transcript):
    return {"type": "response.output_audio_transcript.done", "transcript": transcript}


def kinds(events):
    return [type(e).__name__ for e in events]


def test_profile_validation_and_registry():
    registry.validate_profile({"protocol": "nemotron", **PROFILE})
    assert registry.create_session({"protocol": "nemotron", **PROFILE}).info.policy.barge_cut is False
    for bad in ({"model": "m"}, {**PROFILE, "endpoint": "http://x"}, {**PROFILE, "voice": "v"},
                {**PROFILE, "auth_format": "no placeholder"}):
        with pytest.raises(ValueError):
            N.validate_profile({"protocol": "nemotron", **bad})


def test_ascii_and_payload():
    assert N.sanitize_ascii("“café” — ok… ") == '"cafe" - ok... '
    s = session()
    payload = s.session_payload(config(instructions="Résumé"))
    assert payload["instructions"].startswith("Resume\n\nNote. ### Page")
    assert payload["tools"] == [{"type": "function", "name": "browser_click", "description": "Click an element",
                                 "parameters": {"type": "object", "properties": {}}}]
    assert payload["audio"]["input"]["format"] == {"type": "audio/pcm", "rate": 24000}
    assert s._prompt_facts["start_page_truncated"] is False


def test_start_observation_is_cut_to_the_prompt_limit():
    cfg = config(page="### Page\n### Snapshot\n" + "x" * 400)
    full = session()
    full._config = cfg
    size = full.session_payload(cfg) and full._prompt_facts["rendered_prompt_chars"]
    s = session(max_prompt_chars=size - 100)
    s._config = cfg
    payload = s.session_payload(cfg)
    assert payload["instructions"].endswith(N.TRUNCATED)
    assert s._prompt_facts == {"start_page_truncated": True, "start_page_orig_chars": 428,
                               "start_page_sent_chars": 328, "rendered_prompt_chars": size - 100}
    state = "### Page\n### Snapshot\n" + "x" * 400
    assert s.delivered_state(state, initial=True) == state[:322 - len(N.TRUNCATED)] + N.TRUNCATED
    assert s.delivered_state("later “state”") == 'later "state"'
    cut = session(max_prompt_chars=size - 405)  # the cut falls before the snapshot: no state was delivered
    cut._config = cfg
    cut.session_payload(cfg)
    assert cut.delivered_state(state, initial=True) is None
    with pytest.raises(ValueError):
        session(max_prompt_chars=50).session_payload(cfg)


def test_voiced_audio_opens_and_silence_closes_a_response():
    s = session()
    out = feed(s, audio(SILENT), text("Hi"), audio(VOICED), audio(VOICED), final("Hi there."), audio(SILENT),
               audio(SILENT))
    assert kinds(out) == ["ResponseStarted", "OutputTranscript", "AudioOut", "AudioOut", "OutputTranscript"]
    assert out[0].response_id == "vc-r1" and out[2].item_id == "vc-r1-a1" and len(out[2].pcm) == 3840
    assert (out[4].text, out[4].final) == ("Hi there.", False)
    out = feed(s, audio(SILENT))  # the third silent packet after a final transcript
    assert kinds(out) == ["AudioEnd", "ResponseDone", "OutputTranscript"]
    assert out[2].final and out[2].text == "Hi there." and out[1].output_items == ("vc-r1-a1",)
    assert feed(s, audio(SILENT)) == []


def test_hangover_without_final_and_text_only_response():
    s = session()
    feed(s, audio(VOICED))
    assert feed(s, *[audio(SILENT)] * 9) == []
    out = feed(s, audio(SILENT))
    assert kinds(out) == ["AudioEnd", "ResponseDone"]  # unconfirmed: its transcript may still come
    s = session()
    feed(s, text("Words."))
    assert feed(s, *[audio(SILENT)] * 20) == []  # no audio and no final: stays open
    feed(s, final("Words."))
    assert feed(s, *[audio(SILENT)] * 9) == []
    assert kinds(feed(s, audio(SILENT))) == ["AudioEnd", "ResponseDone", "OutputTranscript"]


def test_delayed_final_belongs_to_the_previous_response():
    s = session()
    feed(s, text("Opening the"), audio(VOICED), *[audio(SILENT)] * 10, text("Now saving"), audio(VOICED))
    out = feed(s, final("Opening the page first."))
    assert [(e.item_id, e.text, e.final) for e in out] == [("vc-r1-a1", "Opening the page first.", True)]
    out = feed(s, final("Now saving the form."))
    assert [(e.item_id, e.text, e.final) for e in out] == [("vc-r2-a1", "Now saving the form.", False)]


def test_open_response_wins_a_final_that_extends_it():
    s = session()
    feed(s, text("Sure"), audio(VOICED), *[audio(SILENT)] * 10, text("I will open"), audio(VOICED))
    out = feed(s, final("I will open the page."))
    assert [(e.item_id, e.text, e.final) for e in out] == [("vc-r1-a1", "Sure", True),
                                                           ("vc-r2-a1", "I will open the page.", False)]


def test_unconfirmed_responses_expire_in_order():
    s = session()
    for _ in range(N.UNCONFIRMED_LIMIT):
        feed(s, audio(VOICED), *[audio(SILENT)] * 10)
    out = feed(s, audio(VOICED), *[audio(SILENT)] * 10)
    settled = [e for e in out if isinstance(e, OutputTranscript)]
    assert [(e.item_id, e.final) for e in settled] == [("vc-r1-a1", True)]


def test_calls_vad_and_errors():
    s = session()
    out = feed(s, audio(VOICED), {"type": "response.function_call_arguments.done", "call_id": "c1",
                                  "name": "browser_click", "arguments": ""})
    assert kinds(out) == ["ResponseStarted", "AudioOut", "ResponseStarted", "ToolCallEvent", "ResponseDone"]
    call = out[3].call
    assert (call.call_id, call.arguments, call.response_id, call.item_id, out[2].kind) == (
        "c1", "{}", "vc-call-1", "c1", "tools")
    assert feed(s, {"type": "input_audio_buffer.speech_stopped"}) == []  # no speech is open
    start, = feed(s, {"type": "input_audio_buffer.speech_started", "item_id": "x"})
    stop, = feed(s, {"type": "input_audio_buffer.speech_stopped", "item_id": "x", "audio_end_ms": 900})
    assert isinstance(start, SpeechStarted) and (start.item_id, start.audio_ms, start.lag_s) == ("vc-vad-1", None, 0.85)
    assert isinstance(stop, SpeechStopped) and (stop.item_id, stop.audio_ms, stop.lag_s) == ("vc-vad-1", 900, None)
    error, = feed(s, {"type": "error", "error": {"code": "bad_frame"}})
    assert isinstance(error, ProviderError) and error.data == {"error": {"code": "bad_frame"}} and not error.failure
    with pytest.raises(SessionError):
        feed(s, {"type": "session.end"})


class Server:
    def __init__(self, error=None):
        self.received, self.error = [], error

    async def handler(self, request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.auth = request.headers.get("Authorization")
        await ws.send_str(json.dumps({"type": "session.created"}))
        async for msg in ws:
            e = json.loads(msg.data)
            self.received.append(e)
            if e["type"] == "session.update":
                reply = self.error or {"type": "session.updated",
                                       "session": {**e["session"], "tools": json.dumps(e["session"]["tools"])}}
                await ws.send_str(json.dumps(reply))
            elif e["type"] == "session.close":
                await ws.send_str(json.dumps({"type": "session.end", "stats": {"turns": 1}}))
        return ws


async def serve(server):
    app = web.Application()
    app.router.add_get("/rt", server.handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return f"ws://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/rt", runner.cleanup


def test_start_tool_result_and_close(monkeypatch):
    monkeypatch.delenv(N.KEY_ENV, raising=False)

    async def main():
        server = Server()
        url, cleanup = await serve(server)
        try:
            s = N.NemotronSession({"model": "m", "endpoint": url})
            record = await s.start(config())
            assert record.tools == ("browser_click",) and record.notes["start_page_truncated"] is False
            assert record.notes["start_observation"].endswith('- button "Save"')
            await s.send_audio(bytes(3840))
            await s.tool_result(ToolResult("c1", (text_block("done — “ok”"),)))
            await s.close()
            assert s.end_stats == {"turns": 1} and s.close_error is None and server.auth is None
            assert [e["type"] for e in server.received] == ["session.update", "input_audio_buffer.append",
                                                            "conversation.item.create", "session.close"]
            assert server.received[2]["item"] == {"type": "function_call_output", "call_id": "c1",
                                                  "output": '{"result": "done - \\"ok\\""}'}
        finally:
            await cleanup()
        failing = Server({"type": "error", "error": {"type": "instructions_too_long"}})
        url, cleanup = await serve(failing)
        try:
            with pytest.raises(SessionError) as exc:
                await N.NemotronSession({"model": "m", "endpoint": url}).start(config())
            assert exc.value.kind == "infra"
        finally:
            await cleanup()
        with pytest.raises(SessionError) as exc:
            await N.NemotronSession({"model": "m", "endpoint": "ws://127.0.0.1:9/none"}).start(config())
        assert exc.value.where == "connect"
    asyncio.run(main())


# ------------------------------------------------------------------------------------------- strategy
class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return round(self.t, 3)

    def raw(self):
        return self.t


class Host:
    rate, tick_s = 24000, 0.01

    def __init__(self):
        self.clock, self.events = Clock(), []
        self.info, self.session = N.INFO, None

    def emit(self, event):
        self.events.append(event)

    def response_seq(self, response_id):
        return 7

    def latest_seq(self):
        return 7

    def end_response(self, response_id, *, status, **_):
        self.events.append(ResponseEnded(self.clock.now(), response_id=response_id, status=status))


def run(strategy, host, until, step=0.01):
    while host.clock.t < until - 1e-9:
        host.clock.t += step
        strategy.tick(host.clock.t)


def strategy():
    host = Host()
    return SegmentedSpeech(host), host


def test_speech_is_reported_at_playback_start_with_backdated_end():
    st, host = strategy()

    async def main():
        await st.on_event(AudioOut(0.0, response_id="vc-r1", item_id="vc-r1-a1", pcm=bytes(48000)))  # 1 s
        run(st, host, 1.5)  # played out at 1.01, still open (silence hangover)
        assert st.player.playing and st.last_playback_t(host.clock.t) == pytest.approx(1.01)
        await st.on_event(AudioEnd(0.0, response_id="vc-r1", item_id="vc-r1-a1"))
        await st.on_event(OutputTranscript(0.0, response_id="vc-r1", item_id="vc-r1-a1", text="Hello.", final=True))
        run(st, host, 1.6)
    asyncio.run(main())
    started, speech, ended = host.events
    assert isinstance(started, PlaybackStarted) and started.t == 0.01
    assert isinstance(speech, AgentSpeech) and (speech.t, speech.audio_start_t, speech.text, speech.duration_s,
                                                speech.seq) == (0.01, 0.01, "Hello.", 1.0, 7)
    assert isinstance(ended, PlaybackEnded) and ended.reason == "finished" and ended.t == pytest.approx(1.01)
    assert ended.played_ms == ended.received_ms == 1000
    assert [(s.seq, s.start_t, round(s.end_t, 3)) for s in st.speech_spans(host.clock.t)] == [(7, 0.01, 1.01)]


def test_queued_unsettled_and_unplayed_speech():
    st, host = strategy()

    async def main():
        await st.on_event(AudioOut(0.0, response_id="vc-r1", item_id="vc-r1-a1", pcm=bytes(24000)))
        await st.on_event(AudioEnd(0.0, response_id="vc-r1", item_id="vc-r1-a1"))
        await st.on_event(AudioOut(0.0, response_id="vc-r2", item_id="vc-r2-a1", pcm=bytes(24000)))
        await st.on_event(AudioEnd(0.0, response_id="vc-r2", item_id="vc-r2-a1"))  # closes while queued
        await st.on_event(OutputTranscript(0.0, response_id="vc-r2", item_id="vc-r2-a1", text="Two.", final=True))
        await st.on_event(OutputTranscript(0.0, response_id="vc-r3", item_id="vc-r3-a1", text="Three.", final=False))
        await st.on_event(AudioEnd(0.0, response_id="vc-r3", item_id="vc-r3-a1"))
        await st.on_event(OutputTranscript(0.0, response_id="vc-r3", item_id="vc-r3-a1", text="Three.", final=True))
        assert [type(e).__name__ for e in host.events] == ["AgentSpeech"]  # text without audio: never heard
        assert host.events[0].audio_start_t is None and host.events[0].item_id == "vc-r3-a1"
        run(st, host, 0.7)  # the first item has ended, the second one plays
        await st.on_event(AudioOut(0.0, response_id="vc-r4", item_id="vc-r4-a1", pcm=bytes(96000)))
        await st.on_event(OutputTranscript(0.0, response_id="vc-r4", item_id="vc-r4-a1", text="Four", final=False))
        st.freeze(host.clock.t)
    asyncio.run(main())
    speech = [e for e in host.events if isinstance(e, AgentSpeech)]
    assert [(e.item_id, e.text, e.played) for e in speech] == [
        ("vc-r3-a1", "Three.", False), ("vc-r2-a1", "Two.", True), ("vc-r4-a1", "Four", False)]
    assert speech[1].t == speech[1].audio_start_t == pytest.approx(0.51, abs=0.011)
    ends = [(e.item_id, e.reason) for e in host.events if isinstance(e, PlaybackEnded)]
    assert ends == [("vc-r1-a1", "finished"), ("vc-r2-a1", "episode_end")]
    closed = [e.response_id for e in host.events if isinstance(e, ResponseEnded)]
    assert closed == ["vc-r4"]  # the response that was open when the trial ended
