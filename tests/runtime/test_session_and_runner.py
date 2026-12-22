"""The OpenAI Realtime session against a scripted server, and the runner end to end on fakes."""
import asyncio
import json
from dataclasses import replace

import pytest

from duplexcua.agents import registry
from duplexcua.agents.realtime.openai import (CompatibleRealtimeSession, OpenAIRealtimeSession, classify_error,
                                              cost_usd, PRICES, rate_limit_info, validate_profile)
from duplexcua.api import (AudioOut, HeardAudio, Observation, ProviderError, ResponseDone, SessionClosed,
                           SessionConfig, SessionError, SpeechStarted, ToolCallEvent, ToolResult, ToolSpec, text_block)
from duplexcua.audio.clips import ClipLibrary
from duplexcua.envs.web.env import WebEnvironment, WebParts
from duplexcua.envs.web.profile import WEB_PROFILE
from duplexcua.runner.trial import Runner
from duplexcua.trace import read_trace, validate_trace
from tests.runtime.support import (LOCATOR, SPEAKER, FakeApp, FakeBrowser, FakeTools, ScriptedServer, World, build_library,
                                   dom_reader, serve)

KEY = "sk-test-not-a-real-key"
OPENING = "Please open the demo page and save the form"
CARD = {"item_id": "demo-01-control", "task_id": "demo-01", "template_id": "demo", "app": "demo", "type": "control",
        "language": "en", "start_url": "http://localhost:1/start", "timeout_s": 20,
        "opening": [{"text": OPENING, "pause_after": 0.0}], "events": [],
        "expect": {"pre": {"fn": "check_saved", "params": {"saved": 1}}},
        "fallback_reply": "Yes please go ahead", "fallback_replies": {}}
STEPS = {"e1": {"url": "http://localhost:1/page1", "set": {"saved": 1}}}
CHECKS = {"check_saved": lambda w, p: {"passed": w.state["saved"] == p["saved"], "details": ["PASS saved"]}}
SNAPSHOT = "### Ran\nclick\n### Page\n- Page URL: http://x/\n### Snapshot\n- button [ref=e{n}]"


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)


def config():
    return SessionConfig(instructions="Be brief.", tools=(ToolSpec("browser_click", "Click", {
        "$schema": "x", "type": "object"}),), initial_observation=Observation("obs0001", (text_block("start page"),)))


async def session_on(script):
    server = ScriptedServer(script)
    url, cleanup = await serve(server)
    session = OpenAIRealtimeSession(url=url)
    return server, session, cleanup


def test_setup_folding_truncate_and_events():
    async def script(s, e):
        if e["type"] == "input_audio_buffer.append":
            await s.created("r1")
            await s.audio_item("r1", "m1", 0.1, "Hello.")
            await s.call("r1", "fc1", "c1", "browser_click", {"target": "e1"})
            await s.done("r1", output=["m1"])
            await s.vad_start(100, "u1")
            await s.send({"type": "error", "error": {"type": "invalid_request_error", "event_id": "dcx_rc1",
                                                     "message": f"echo {KEY}"}})
        elif e["type"] == "response.create":
            await s.ws.close()

    async def main():
        server, session, cleanup = await session_on(script)
        try:
            record = await session.start(config())
            assert record.model == "gpt-realtime-2.1" and record.tools == ("browser_click",)
            await session.send_audio(b"\x00\x00" * 2400)
            events, stream = [], session.events()
            async for ev in stream:
                events.append(ev)
                if isinstance(ev, ProviderError):
                    break
            for n in (1, 2, 3):
                await session.tool_result(ToolResult("c1", (text_block(SNAPSHOT.format(n=n)),)))
            await session.tool_result(ToolResult("c1", (text_block("no page state"),)))
            await session.interrupt([HeardAudio("m1", "r1", 40, True), HeardAudio("m2", "r1", 0, False)])
            await session.request_response()
            events += [ev async for ev in session.events()]
        finally:
            usage = await session.close()
            await cleanup()
        return server, events, usage

    server, events, usage = asyncio.run(main())
    update = server.sent("session.update")[0]["session"]
    assert update["instructions"] == "Be brief." and update["audio"]["output"]["voice"] == "marin"
    assert update["tools"] == [{"type": "function", "name": "browser_click", "description": "Click",
                                "parameters": {"type": "object"}}]
    assert server.auth == f"Bearer {KEY}"
    kinds = [type(e) for e in events]
    assert kinds.count(AudioOut) == 1 and kinds[-1] is SessionClosed
    call = next(e for e in events if isinstance(e, ToolCallEvent)).call
    assert (call.call_id, call.name, call.item_id, call.response_id) == ("c1", "browser_click", "fc1", "r1")
    done = next(e for e in events if isinstance(e, ResponseDone))
    assert done.status == "completed" and done.output_items == ("m1",) and done.usage.cost == pytest.approx(0.00104)
    assert next(e for e in events if isinstance(e, SpeechStarted)).audio_ms == 100
    error = next(e for e in events if isinstance(e, ProviderError))
    assert error.refused == "response" and error.failure is None and KEY not in json.dumps(dict(error.data))
    sent = [(e["type"], e.get("item_id") or e.get("item", {}).get("id"), e.get("previous_item_id"))
            for e in server.received if e["type"] != "session.update"]
    assert sent == [
        ("conversation.item.create", "dcx_page0", None),
        ("conversation.item.delete", "dcx_page0", None),  # the start page goes with the first observation
        ("conversation.item.create", "dcx_o0001", None),
        ("conversation.item.delete", "dcx_o0001", None),  # the older observation is folded in place
        ("conversation.item.create", "dcx_o0001f", "fc1"),
        ("conversation.item.create", "dcx_o0002", None),
        ("conversation.item.delete", "dcx_o0002", None),
        ("conversation.item.create", "dcx_o0002f", "fc1"),
        ("conversation.item.create", "dcx_o0003", None),
        ("conversation.item.create", "dcx_o0004", None),  # a result without page state folds nothing
        ("conversation.item.truncate", "m1", None),
        ("conversation.item.delete", "m2", None),
        ("response.create", None, None)]
    folded = server.received[5]["item"]["output"]
    assert folded == "### Ran\nclick\n### Page\n- Page URL: http://x/\n[snapshot of an earlier turn omitted]"
    assert server.received[-1]["event_id"] == "dcx_rc1" and server.received[-3]["audio_end_ms"] == 40
    assert usage.tokens["text_in"] == 100 and usage.cost == pytest.approx(0.001, abs=1e-4)


def test_setup_failures_are_classified(monkeypatch):
    async def start(script, **env):
        server, session, cleanup = await session_on(script)
        try:
            await session.start(config())
        finally:
            await session.close()
            await cleanup()

    async def refuse(s, e):
        if e["type"] == "session.update":
            await s.send({"type": "error", "error": {"type": "rate_limit_error", "code": "rate_limit_exceeded",
                                                     "message": "try again in 250ms"}})

    with pytest.raises(SessionError) as info:
        asyncio.run(start(refuse))
    assert info.value.kind == "rate_limit" and info.value.details["rate_limit"]["retry_after_s"] == 0.25
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(SessionError) as info:
        asyncio.run(start(refuse))
    assert info.value.kind == "quota" and info.value.where == "connect"


def test_error_and_cost_helpers_and_profiles():
    assert classify_error({"type": "insufficient_quota"}) == "quota"
    assert classify_error({"code": "server_error"}) == "infra" and classify_error({"type": "x_rate_limit_y"}) == "rate_limit"
    assert classify_error({"type": "invalid_request_error"}) is None
    assert rate_limit_info({"code": "rate_limit_exceeded", "message": "try again in 3.179s"}, "error")["retry_after_s"] == 3.179
    usage = {"input_token_details": {"text_tokens": 1000, "audio_tokens": 200, "cached_tokens_details": {
        "text_tokens": 500, "audio_tokens": 100}}, "output_token_details": {"text_tokens": 50, "audio_tokens": 300}}
    want = (500 * 4 + 500 * 0.4 + 100 * 32 + 100 * 0.4 + 50 * 24 + 300 * 64) / 1e6
    assert cost_usd(usage, PRICES["gpt-realtime-2.1"]) == pytest.approx(want)
    validate_profile({"protocol": "openai_realtime", "model": "gpt-realtime-2.1"})
    for bad in ({"protocol": "openai_realtime", "model": "other"},
                {"protocol": "openai_realtime", "model": "m", "endpoint": "https://x.example/v1"},
                {"protocol": "openai_realtime", "model": "m", "endpoint": "wss://x.example/v1", "extra": "1"}):
        with pytest.raises(ValueError):
            validate_profile(bad)
    with pytest.raises(ValueError):
        registry.validate_profile({"protocol": "unknown"})
    session = registry.create_session({"protocol": "openai_realtime", "model": "m", "endpoint": "wss://x.example/v1"})
    assert isinstance(session, CompatibleRealtimeSession) and session.url == "wss://x.example/v1?model=m"
    payload = session.session_payload(replace(config(), tools=()))
    assert "voice" not in payload["audio"]["output"]


# ------------------------------------------------------------------------------------------- runner
def run_trial(tmp_path, script, card=CARD, profile=WEB_PROFILE, steps=STEPS):
    async def main():
        world = World(steps, checks=CHECKS)
        server = ScriptedServer(script)
        url, cleanup = await serve(server)
        root = build_library(tmp_path / "audio", {**card, "events": card["events"]})
        try:
            parts = WebParts(FakeApp(world), FakeBrowser(world), FakeTools(world), dom_reader(world),
                             lambda app, fn, params: world.check(fn, params))
            result = await Runner(profile).run_trial(
                card, session=OpenAIRealtimeSession(url=url), env=WebEnvironment(card, parts),
                library=ClipLibrary(root / SPEAKER, [OPENING]), out_dir=tmp_path / "trial",
                ledger=tmp_path / "ledger.jsonl")
        finally:
            await cleanup()
        return result, server
    return asyncio.run(main())


def test_trial_with_a_tool_call_and_finish(tmp_path):
    async def script(s, e):
        if e["type"] == "input_audio_buffer.append" and s.appends == 4:
            await s.vad_start(300, "u1")
        elif e["type"] == "input_audio_buffer.append" and s.appends == 18:
            await s.vad_stop(1500, "u1")
            await s.created("r1")
            await s.audio_item("r1", "m1", 0.3, "Opening it.")
            await s.call("r1", "fc1", "c1", "browser_click", {"target": "e1"})
            await s.done("r1")
        elif e["type"] == "response.create":
            await s.created("r2")
            await s.call("r2", "fc2", "c2", "finish_task", {"answer": "done"})
            await s.done("r2")

    result, server = run_trial(tmp_path, script)
    assert (result.outcome, result.reason) == ("completed", "terminate")
    trial = tmp_path / "trial"
    assert validate_trace(trial / "trace.jsonl") == []
    trace = read_trace(trial / "trace.jsonl")
    assert set(trace.header.capabilities) == {"input_receipts", "playback"}
    kinds = [e["kind"] for e in trace.events]
    for kind in ("utterance_start", "audio_delivered", "vad_speech_started", "response_start", "tool_call",
                 "tool_return", "observation", "state_change", "agent_speech", "agent_audio_end", "episode_end"):
        assert kind in kinds, kind
    calls = trace.of("tool_call")
    assert [(c["name"], c["action"], c["call_id"]) for c in calls] == [
        ("browser_click", "browser_click", "c1"), ("terminate", "finish_task", "c2")]
    assert [r.get("locator") for r in trace.of("tool_return")] == [LOCATOR, None]
    assert trace.of("vad_speech_stopped")[0]["received"] == {"first": ["open0"], "complete": ["open0"]}
    assert trace.of("agent_speech")[0]["heard"]["text"] == "Opening it."
    assert trace.of("state_change")[0]["change"] == "demo.saved_changed"
    assert sorted(p.name for p in (trial / "observations").iterdir()) == ["0001.txt", "0002.txt"]
    final = json.loads((trial / "final_state.json").read_text())
    assert final["version"] == 1 and final["checks"]["main"]["passed"] is True and final["checks"]["main"]["fn"] == "check_saved"
    meta = json.loads((trial / "meta.json").read_text())
    assert meta["end_reason"] == "terminate" and meta["adapter"] == "openai_realtime" and meta["usage"]["n_responses"] == 2
    assert KEY not in "".join(p.read_text() for p in trial.iterdir() if p.is_file())
    assert [e["type"] for e in server.received if e["type"].startswith("response")] == ["response.create"]


def test_speak_turns_get_replies_and_the_third_ends_the_trial(tmp_path):
    profile = replace(WEB_PROFILE, reminder=replace(WEB_PROFILE.reminder, quiet_s=0.3),
                      simulator=replace(WEB_PROFILE.simulator, reply_delay_s=0.1))

    async def script(s, e):
        if e["type"] == "input_audio_buffer.append" and s.appends in (18, 45, 72):
            rid = f"r{s.appends}"
            await s.created(rid)
            await s.audio_item(rid, f"m{s.appends}", 0.2, "Sure.")
            await s.done(rid)

    result, _ = run_trial(tmp_path, script, profile=profile)
    assert result.reason == "idle"
    trace = read_trace(tmp_path / "trial" / "trace.jsonl")
    replies = [e for e in trace.of("utterance_start") if e["role"] == "reminder"]
    assert [e["utt_id"] for e in replies] == ["reply1", "reply2"] and replies[0]["text"] == "Yes please go ahead"


def test_provider_failure_gives_no_result(tmp_path):
    async def script(s, e):
        if e["type"] == "input_audio_buffer.append" and s.appends == 5:
            await s.send({"type": "error", "error": {"type": "insufficient_quota", "message": "no credit"}})

    result, _ = run_trial(tmp_path, script)
    assert (result.outcome, result.reason) == ("quota_exhausted", "quota_exhausted")
    trace = read_trace(tmp_path / "trial" / "trace.jsonl")
    assert trace.of("infra_failure")[0]["outcome"] == "quota_exhausted" and trace.of("error")[0]["source"] == "adapter"


@pytest.mark.parametrize("exc", [TimeoutError, ConnectionError])
def test_setup_failure_has_no_delivery_evidence(tmp_path, monkeypatch, exc):
    async def unavailable(self, out_dir):
        raise exc("before opening")

    monkeypatch.setattr(WebEnvironment, "reset", unavailable)
    with pytest.raises(exc, match="before opening"):
        run_trial(tmp_path, None)
    assert not (tmp_path / "trial/trace.jsonl").exists()
    assert not (tmp_path / "trial/meta.json").exists()


@pytest.mark.parametrize("exc, outcome, kind", [(TimeoutError, "completed", None),
                                                (ConnectionError, "invalid", "client_error")])
def test_web_request_failure_keeps_original_classification(tmp_path, monkeypatch, exc, outcome, kind):
    from duplexcua.runner.trial import _Trial

    async def fail(self):
        raise exc("during trial")

    async def idle(server, event):
        pass

    monkeypatch.setattr(_Trial, "run", fail)
    result, _ = run_trial(tmp_path, idle)
    assert (result.outcome, result.kind) == (outcome, kind)
    if exc is TimeoutError:
        assert result.reason == "timeout"
