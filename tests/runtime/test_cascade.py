"""The cascaded session: its detector and text rules, the session against scripted servers, and a trial end to
end."""
import asyncio
import json
import warnings

import numpy as np
import pytest

from duplexcua.agents import registry
from duplexcua.agents.reference.cascade import CascadeSession
from duplexcua.agents.reference.speech import text as T
from duplexcua.agents.reference.speech.vad import StreamVAD, VadParams
from duplexcua.api import (AudioOut, HeardAudio, InputTranscript, Notice, Observation, ObservationPolicy,
                           OutputTranscript, ResponseDone, ResponseStarted, SessionConfig, SessionError, ToolResult,
                           ToolSpec, text_block)
from duplexcua.audio.clips import ClipLibrary
from duplexcua.audio.player import played_text
from duplexcua.envs.web.env import WebEnvironment, WebParts
from duplexcua.envs.web.profile import WEB_PROFILE
from duplexcua.runner.annotate import input_receipts
from duplexcua.runner.trial import Runner
from duplexcua.trace import read_trace, validate_trace
from tests.runtime.support import SPEAKER, FakeApp, FakeBrowser, FakeTools, World, build_library, dom_reader
from tests.runtime.support_speech import (MODEL, TTS_S_PER_CHAR, SpeechServers, call, energy, say, serve_speech,
                                          silence, tone)

KEY = "sk-test-not-a-real-key"
FRAME = 3200  # bytes of one 100 ms input frame
CALL_RUNNING = "(the call is still running)"
SNAPSHOT = "### Ran\nclick {n}\n### Page\n- Page URL: http://x/{n}\n### Snapshot\n- button [ref=e{n}]"


# ------------------------------------------------------------------------------------------- pure parts
def test_stream_vad_start_and_end_follow_the_durations():
    probs = iter([0.0] * 10 + [0.9] * 30 + [0.4] * 3 + [0.0] * 40)  # 0.4: above neg_threshold while speaking
    vad = StreamVAD(lambda w: next(probs))
    out = []
    for _ in range(83):
        out += [(kind, pos, vad.pos) for kind, pos in vad.feed(np.zeros(512, np.float32))]
    (k1, start, at1), (k2, end, at2) = out
    assert (k1, start, at1) == ("start", 10 * 512, 12 * 512)  # 2 windows = 64 ms >= min_speech 50 ms
    assert k2 == "end" and end == 43 * 512  # the 0.4 windows still count as speech (hysteresis)
    assert at2 - end == 18 * 512  # 18 silent windows = 576 ms >= min_silence 550 ms
    assert (VadParams().min_speech_s, VadParams().min_silence_s) == (0.05, 0.55)


def test_stream_vad_ignores_a_blip_shorter_than_min_speech():
    probs = iter([0.9] + [0.0] * 30)
    assert StreamVAD(lambda w: next(probs)).feed(np.zeros(31 * 512, np.float32)) == []


def test_sentences_join_back_and_played_text():
    text = "好的，我先打开第一封邮件。然后标成已读！OK. Done"
    parts = T.sentences(text)
    assert "".join(parts) == text and parts == ["好的，我先打开第一封邮件。", "然后标成已读！", "OK.", " Done"]
    assert T.sentences("“好的。”然后呢？") == ["“好的。”", "然后呢？"]
    n = [(p, 24000) for p in ["一二三四。", "五六七八。"]]  # 1 s each
    assert played_text(n, 12000) == "一二" and played_text(n, 24000) == "一二三四。"
    assert played_text(n, 36000) == "一二三四。五六" and played_text(n, 9e9) == "一二三四。五六七八。"
    assert T.speech_language("好 ok") == "Chinese" and T.speech_language("ok") == "English"


def test_long_first_sentence_is_cut_after_its_first_phrase():
    zh = "好的，我先打开收件箱找到图书馆四月五号发来的那封邮件，然后回复他。再见。"
    parts = T.speech_chunks(zh)  # "好的，" is too short to play alone: the cut is after the next clause
    assert parts[0] == "好的，我先打开收件箱找到图书馆四月五号发来的那封邮件，" and "".join(parts) == zh
    assert parts[-1] == "再见。" and len(parts) == 3
    assert T.speech_chunks("好的，我来点。") == ["好的，我来点。"]
    en = "Sure, I will open the inbox, find the message from the library and answer it now. Bye."
    parts = T.speech_chunks(en)
    assert parts[0] == "Sure, I will open the inbox," and "".join(parts) == en and len(parts) == 3
    whole = "Pay 1,000 euros to the account of the landlord right now for the rent of May please."
    assert T.speech_chunks(whole) == [whole]  # no clause break
    only_short = "好的，" + "我" * 30 + "。"  # its one clause boundary closes a short phrase: not cut
    assert T.speech_chunks(only_short) == [only_short]


def test_profiles_and_registry(monkeypatch):
    good = {"protocol": "cascade", "model": "m", "endpoint": "https://llm.example/v1", "asr_url": "http://s.example"}
    registry.validate_profile(good)
    registry.validate_profile({**good, "tts_url": "https://tts.example", "auth": "bearer", "enable_thinking": True,
                               "auth_header": "api-key", "auth_format": "{key}", "headers": {"x-team": "a"}})
    for bad in ({**good, "auth": "basic"}, {**good, "endpoint": "ftp://x"}, {**good, "extra": "1"},
                {**good, "asr_url": "http://u:p@s.example"}, {k: v for k, v in good.items() if k != "asr_url"},
                {**good, "enable_thinking": "no"}, {**good, "auth_format": "Bearer"}):
        with pytest.raises(ValueError):
            registry.validate_profile(bad)
    session = registry.create_session(good)
    assert isinstance(session, CascadeSession) and session.info.protocol == "cascade"
    assert session.sampling == {"temperature": 0.0, "max_tokens": 1024,
                                "chat_template_kwargs": {"enable_thinking": False}}
    assert "chat_template_kwargs" not in registry.create_session({**good, "enable_thinking": None}).sampling
    policy = session.info.policy
    assert (policy.finish_speech_wait_s, policy.finish_input_rule) == (120.0, "committed")
    assert len({CascadeSession(good)._group for _ in range(3)}) == 3  # synthesis groups are unique per session
    monkeypatch.delenv("DUPLEXCUA_MODEL_API_KEY", raising=False)
    with pytest.raises(SessionError) as failure:
        asyncio.run(CascadeSession({**good, "auth": "bearer"}).start(config()))
    assert failure.value.kind == "quota"


# ------------------------------------------------------------------------------------------- the session
def config(**options):
    return SessionConfig(
        instructions="Be brief.", tools=(ToolSpec("browser_click", "Click", {"$schema": "x", "type": "object"}),),
        initial_observation=Observation("obs0001", (text_block("start page"),)), language="en",
        observations=ObservationPolicy(), options={"call_running": CALL_RUNNING, **options})


class Driver:
    """Feeds a session audio in real time and collects its events."""

    def __init__(self, session):
        self.session, self.events, self.heard = session, [], []
        session.playback_probe = lambda: self.heard
        self._reader = asyncio.create_task(self._read())

    async def _read(self):
        async for event in self.session.events():
            self.events.append(event)

    async def feed(self, pcm, pace=0.02):
        for i in range(0, len(pcm), FRAME):
            await self.session.send_audio(pcm[i:i + FRAME].ljust(FRAME, b"\x00"))
            await asyncio.sleep(pace)

    async def until(self, predicate, timeout=5.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while not predicate(self.events):
            assert asyncio.get_running_loop().time() < deadline, [type(e).__name__ for e in self.events]
            await self.session.send_audio(silence(0.1))
            await asyncio.sleep(0.02)

    def of(self, kind):
        return [e for e in self.events if isinstance(e, kind)]

    async def close(self):
        self._reader.cancel()
        return await self.session.close()


def run_session(llm, body, *, profile=None, asr_texts=(), **server_options):
    async def main():
        servers = SpeechServers(llm, asr_texts, **server_options)
        base, cleanup = await serve_speech(servers)
        try:
            session = CascadeSession({"protocol": "cascade", "model": MODEL, "endpoint": f"{base}/v1",
                                      "asr_url": base, **(profile or {})}, vad_probability=lambda: energy)
            record = await session.start(config())
            driver = Driver(session)
            try:
                result = await body(driver, servers)
            finally:
                usage = await driver.close()
            return result, servers, record, usage
        finally:
            await cleanup()
    return asyncio.run(main())


def done(n):
    return lambda events: len([e for e in events if isinstance(e, ResponseDone)]) >= n


def test_turn_transcript_response_speech_and_tool_result():
    llm = lambda n, body: (0.02, [say("Sure, opening it.", call("c1", "browser_click", {"target": "e1"})),
                                  say("All done.")][n - 1])

    async def body(d, servers):
        await d.feed(silence(0.2) + tone(0.6) + silence(0.2))
        await d.until(lambda ev: any(isinstance(e, OutputTranscript) for e in ev))
        delivery = await d.session.tool_result(ToolResult("c1", (text_block(SNAPSHOT.format(n=1)),)))
        await d.session.request_response()
        await d.until(done(2))
        return delivery

    delivery, servers, record, usage = run_session(llm, body, asr_texts=["open the page"])
    assert delivery == "sent" and record.voice == "ref.wav" and record.tools == ("browser_click",)
    assert usage.tokens == {"prompt_tokens": 20, "completion_tokens": 10}
    b1, b2 = servers.chats
    assert b1["temperature"] == 0.0 and b1["max_tokens"] == 1024 and b1["tool_choice"] == "auto"
    assert b1["chat_template_kwargs"] == {"enable_thinking": False} and b1["model"] == MODEL
    assert b1["tools"] == [{"type": "function", "function": {"name": "browser_click", "description": "Click",
                                                             "parameters": {"$schema": "x", "type": "object"}}}]
    assert b1["messages"] == [{"role": "system", "content": "Be brief."}, {"role": "user", "content": "start page"},
                              {"role": "user", "content": "open the page"}]
    # a result with an observation came: the start page is gone from the request
    assert [m["role"] for m in b2["messages"]] == ["system", "user", "assistant", "tool"]
    assert b2["messages"][2]["tool_calls"][0]["id"] == "c1" and b2["messages"][3]["tool_call_id"] == "c1"
    assert servers.asr[0]["language"] == "English" and servers.asr[0]["sample_rate"] == 16000
    assert servers.tts[0]["text"] == "Sure, opening it." and servers.tts[0]["language"] == "English"
    assert "authorization" not in {k.lower() for h in servers.headers for k in h}


def test_events_of_a_turn():
    llm = lambda n, body: (0.02, say("Sure, opening it.", call("c1", "browser_click", {"target": "e1"})))

    async def body(d, servers):
        await d.feed(silence(0.2) + tone(0.6))
        await d.until(lambda ev: any(isinstance(e, Notice) and e.name == "reply_tts_done" for e in ev))
        return list(d.events)

    events, *_ = run_session(llm, body, asr_texts=["open the page"])
    kinds = [type(e).__name__ for e in events if not isinstance(e, Notice)]
    assert kinds == ["SpeechStarted", "SpeechStopped", "InputTranscript", "ResponseStarted", "ToolCallEvent",
                     "ResponseDone", "AudioOut", "AudioEnd", "OutputTranscript"]
    started, stopped, heard, response, issued, ended, audio, _, speech = [e for e in events if not isinstance(e, Notice)]
    assert started.item_id == stopped.item_id == heard.item_id == "u001" and stopped.commit_pending
    assert heard.committed and heard.text == "open the page" and heard.start_ms == started.audio_ms
    assert heard.extra["language"] == "English" and heard.extra["placeholders"] == 0
    assert response.response_id == "resp001" and response.requested is False
    assert issued.call.call_id == "c1" and issued.call.response_id == "resp001"
    assert ended.status == "completed" and ended.speech_pending and ended.extra["tool_calls"] == ["browser_click"]
    assert ended.usage.raw == {"prompt_tokens": 10, "completion_tokens": 5}
    assert (audio.item_id, audio.speech_id, audio.text) == ("a001_00", "a001", "Sure, opening it.")
    assert len(audio.pcm) // 2 == int(len("Sure, opening it.") * TTS_S_PER_CHAR * 24000)
    assert (speech.item_id, speech.text, speech.status) == ("a001", "Sure, opening it.", "completed")
    chunk = next(e for e in events if isinstance(e, Notice) and e.name == "tts_chunk")
    assert chunk.data["item_id"] == "a001_00" and chunk.data["duration"] == pytest.approx(0.85)


def test_interruption_cuts_the_context_to_what_was_heard():
    reply = "I will open the first page now. Then I will save the form."

    def llm(n, body):
        if n == 1:
            return 0.02, say(reply, call("c1", "browser_click", {"target": "e1"}))
        return 0.02, say("Okay.")

    async def body(d, servers):
        await d.feed(silence(0.2) + tone(0.5))
        await d.until(lambda ev: len([e for e in ev if isinstance(e, AudioOut)]) == 2)
        # the first sentence has played for 0.8 s (16 of its 31 characters), the second has not started
        d.heard = [HeardAudio("a001_00", "resp001", 800, True), HeardAudio("a001_01", "resp001", 0, False)]
        await d.feed(tone(0.5))
        await d.until(done(2))
        return None

    _, servers, *_ = run_session(llm, body, asr_texts=["open it", "wait"])
    context = servers.chats[1]["messages"]
    assert context[3] == {"role": "assistant", "content": reply[:16],
                          "tool_calls": [call("c1", "browser_click", {"target": "e1"})]}
    # the call is still running when the user's turn is answered: its placeholder result comes first
    assert context[4] == {"role": "tool", "tool_call_id": "c1", "name": "browser_click", "content": CALL_RUNNING}
    assert context[5] == {"role": "user", "content": "wait"}


def test_request_in_flight_is_discarded_and_an_empty_transcript_still_gets_a_response():
    def llm(n, body):
        return (1.5, say("Never spoken.")) if n == 1 else (0.02, say("Yes?"))

    async def body(d, servers):
        await d.feed(silence(0.2) + tone(0.5))
        await d.until(lambda ev: any(isinstance(e, ResponseStarted) for e in ev))
        await d.feed(tone(0.5))
        await d.until(done(2))
        return d.of(ResponseDone), d.of(InputTranscript)

    (responses, transcripts), servers, *_ = run_session(llm, body, asr_texts=["open it", ""])
    assert responses[0].status == "cancelled" and responses[0].details == {"type": "cancelled",
                                                                           "reason": "turn_detected"}
    assert responses[1].status == "completed" and transcripts[1].text == "" and transcripts[1].committed
    assert [m["role"] for m in servers.chats[1]["messages"]] == ["system", "user", "user"]  # no empty message
    assert not [t for t in servers.tts if t["text"] == "Never spoken."]


def test_older_observations_are_folded_and_a_placeholder_is_replaced_in_place():
    llm = lambda n, body: (0.02, say("", call(f"c{n}", "browser_click", {"target": "e1"})))

    async def body(d, servers):
        await d.feed(silence(0.2) + tone(0.5))
        for n in (1, 2):
            await d.until(done(n))
            await d.session.tool_result(ToolResult(f"c{n}", (text_block(SNAPSHOT.format(n=n)),)))
            await d.session.request_response()
        await d.until(done(3))

    _, servers, *_ = run_session(llm, body, asr_texts=["go"])
    tools = [m for m in servers.chats[2]["messages"] if m["role"] == "tool"]
    assert tools[0]["content"] == "### Ran\nclick 1\n### Page\n- Page URL: http://x/1\n[snapshot of an earlier turn omitted]"
    assert tools[1]["content"] == SNAPSHOT.format(n=2)
    assert "start page" not in json.dumps(servers.chats[2]["messages"])


def test_chat_failures_are_classified():
    cases = {(400, "This model's maximum context length is 100 tokens"): ("context_length", None),
             (400, "tool_choice auto requires a parser"): (None, "client"), (500, "boom"): (None, "infra"),
             (401, "no"): (None, "quota")}
    for (status, message), (error, failure) in cases.items():
        llm = lambda n, body: (0.0, status, {"error": {"message": message}})

        async def body(d, servers):
            await d.feed(silence(0.2) + tone(0.5))
            await d.until(done(1))
            return d.of(ResponseDone)[0]

        ended, *_ = run_session(llm, body)
        assert ended.status == "failed" and ended.details["type"] == "failed"
        assert (ended.error.kind if ended.error else None) == error
        assert (ended.failure.kind if ended.failure else None) == failure


def test_recogniser_failure_ends_the_session():
    async def body(d, servers):
        await d.feed(silence(0.2) + tone(0.5))
        for _ in range(40):
            await d.session.send_audio(silence(0.1))
            await asyncio.sleep(0.02)
            if d._reader.done():
                break
        return d._reader.exception()

    failure, *_ = run_session(lambda n, body: (0.0, say("x")), body, asr_status=500)
    assert isinstance(failure, SessionError) and failure.kind == "infra" and failure.status == 500


def test_key_header_formats_and_unlisted_model_warning(monkeypatch):
    monkeypatch.setenv("DUPLEXCUA_MODEL_API_KEY", KEY)

    async def body(d, servers):
        return None

    for profile, name, value in (({"auth": "bearer"}, "Authorization", f"Bearer {KEY}"),
                                 ({"auth": "bearer", "auth_header": "api-key", "auth_format": "{key}",
                                   "headers": {"x-team": "a"}}, "api-key", KEY)):
        _, servers, record, _ = run_session(lambda n, b: (0, say("")), body, profile=profile)
        assert servers.headers[0][name] == value and "warnings" not in record.notes
        assert KEY not in json.dumps(record.notes)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _, servers, record, _ = run_session(lambda n, b: (0, say("")), body, models=("another",))
    assert "does not list model" in record.notes["warnings"][0] and len(caught) == 1


def test_stop_reports_what_was_cut():
    llm = lambda n, body: (0.02, say("First reply."))

    async def body(d, servers):
        await d.feed(silence(0.2) + tone(0.5))
        await d.until(done(1))
        d._reader.cancel()  # as the benchmark does before it stops a session
        return await d.session.stop(), await d.session.stop()

    (events, again), servers, *_ = run_session(llm, body, tts_delay=1.0)
    assert again == ()
    speech = [e for e in events if isinstance(e, OutputTranscript)]
    assert [(e.item_id, e.status, e.final) for e in speech] == [("a001", "incomplete", True)]
    assert sorted(e.name for e in events if isinstance(e, Notice)) == ["reply_tts_done", "tts_cancel"]
    assert len(servers.cancels) == 1 and servers.cancels[0].endswith("/resp001")


# ------------------------------------------------------------------------------------------- receipts
def test_receipts_of_committed_turns():
    events = [
        {"t": 0.5, "kind": "utterance_start", "utt_id": "open0", "clip_start_t": 0.0, "speech_onset_s": 0.5,
         "scheduled_t": 0.0, "duration_s": 1.5},
        {"t": 0.6, "kind": "vad_speech_started", "item_id": "u001", "audio_start_ms": 512, "utt_ids": ["open0"]},
        {"t": 1.5, "kind": "utterance_end", "utt_id": "open0", "scheduled_t": 1.5},
        {"t": 2.1, "kind": "vad_speech_stopped", "item_id": "u001", "audio_end_ms": 1440},
        {"t": 2.2, "kind": "input_transcript", "item_id": "u001", "text": "hello", "utt_ids": ["open0"],
         "diagnostic": True},
        {"t": 2.3, "kind": "input_transcript", "item_id": "u001", "text": "hello", "utt_ids": ["open0"]}]
    assert input_receipts(events, committed=True) == {5: {"first": ["open0"], "complete": ["open0"]}}
    assert input_receipts(events) == {3: {"first": ["open0"], "complete": ["open0"]}}
    empty = [*events[:4], {**events[5], "text": " "}]
    assert input_receipts(empty, committed=True) == {}
    received = [*events[:4], {"t": 2.2, "kind": "input_received", "item_id": "u001", "utt_ids": ["open0"]}]
    assert input_receipts(received, committed=True) == {4: {"first": ["open0"], "complete": ["open0"]}}


# ------------------------------------------------------------------------------------------- a trial
OPENING = "Please open the demo page and save the form"
CARD = {"item_id": "demo-01-control", "task_id": "demo-01", "template_id": "demo", "app": "demo", "type": "control",
        "language": "en", "start_url": "http://localhost:1/start", "timeout_s": 20,
        "opening": [{"text": OPENING, "pause_after": 0.0}], "events": [],
        "expect": {"pre": {"fn": "check_saved", "params": {"saved": 1}}},
        "fallback_reply": "Yes please go ahead", "fallback_replies": {}}
STEPS = {"e1": {"url": "http://localhost:1/page1", "set": {"saved": 1}}}
CHECKS = {"check_saved": lambda w, p: {"passed": w.state["saved"] == p["saved"], "details": ["PASS saved"]}}


def run_trial(tmp_path, llm, session_class=CascadeSession, protocol="cascade", **server_options):
    async def main():
        world = World(STEPS, checks=CHECKS)
        servers = SpeechServers(llm, **server_options)
        base, cleanup = await serve_speech(servers)
        root = build_library(tmp_path / "audio", CARD)
        try:
            parts = WebParts(FakeApp(world), FakeBrowser(world), FakeTools(world), dom_reader(world),
                             lambda app, fn, params: world.check(fn, params))
            session = session_class({"protocol": protocol, "model": MODEL, "endpoint": f"{base}/v1", "asr_url": base},
                                    vad_probability=lambda: energy)
            result = await Runner(WEB_PROFILE).run_trial(
                CARD, session=session, env=WebEnvironment(CARD, parts),
                library=ClipLibrary(root / SPEAKER, [OPENING]), out_dir=tmp_path / "trial")
        finally:
            await cleanup()
        return result, servers
    return asyncio.run(main())


def test_trial_with_a_tool_call_and_finish(tmp_path):
    llm = lambda n, body: (0.02, [say("Sure, opening the page.", call("c1", "browser_click", {"target": "e1"})),
                                  say("All done now.", call("c2", "finish_task", {"answer": "done"}))][n - 1])
    result, servers = run_trial(tmp_path, llm)
    assert (result.outcome, result.reason) == ("completed", "terminate")
    assert validate_trace(tmp_path / "trial" / "trace.jsonl") == []
    trace = read_trace(tmp_path / "trial" / "trace.jsonl")
    assert set(trace.header.capabilities) == {"input_receipts", "playback"}
    transcript = trace.of("input_transcript")[0]
    assert transcript["utt_ids"] == ["open0"] and transcript["received"] == {"first": ["open0"], "complete": ["open0"]}
    assert [e["requested"] for e in trace.of("response_start")] == [False, True]
    assert [e["text"] for e in trace.of("agent_speech")] == ["Sure, opening the page.", "All done now."]
    assert [e["item_id"] for e in trace.of("agent_speech")] == ["a001", "a002"]
    starts = trace.of("agent_audio_start")
    assert [e["item_id"] for e in starts] == ["a001_00", "a002_00"]
    assert [e["heard"]["text"] for e in starts] == ["Sure, opening the page.", "All done now."]
    played = trace.of("agent_speech_played")
    assert [e["played_text"] for e in played] == ["Sure, opening the page.", "All done now."]
    # the completion waited for its own reply to be synthesised and played
    finish = next(e for e in trace.of("tool_call") if e["action"] == "finish_task")
    assert finish["t"] >= trace.of("agent_audio_end")[-1]["t"] - 0.01
    assert servers.chats[0]["messages"][0]["role"] == "system"
    final = json.loads((tmp_path / "trial" / "final_state.json").read_text())
    assert final["checks"]["main"]["passed"] is True
