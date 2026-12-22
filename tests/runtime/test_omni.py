"""The audio-in session: the user's turn as an audio message, the diagnostic transcript, reply cleaning."""
import asyncio
import base64
import io
import wave

import pytest

from duplexcua.agents import registry
from duplexcua.agents.reference.omni import REDACTED, OmniSession, clean_content, redact, wav_bytes
from duplexcua.api import InputCommitted, InputTranscript, Notice, ResponseDone
from duplexcua.trace import read_trace, validate_trace
from tests.runtime.support_speech import MODEL, SpeechServers, call, energy, say, serve_speech, silence, tone
from tests.runtime.test_cascade import Driver, config, done
from tests.runtime.test_cascade import run_trial as run_cascade_trial


def run_session(llm, body, *, profile=None, **server_options):
    async def main():
        servers = SpeechServers(llm, **server_options)
        base, cleanup = await serve_speech(servers)
        try:
            session = OmniSession({"protocol": "omni", "model": MODEL, "endpoint": f"{base}/v1", "asr_url": base,
                                   **(profile or {})}, vad_probability=lambda: energy)
            await session.start(config())
            driver = Driver(session)
            try:
                return await body(driver, servers), servers
            finally:
                await driver.close()
        finally:
            await cleanup()
    return asyncio.run(main())


async def one_turn(d, servers):
    await d.feed(silence(0.2) + tone(0.6))
    await d.until(lambda ev: done(1)(ev) and any(
        isinstance(e, InputTranscript) or (isinstance(e, Notice) and e.name == "asr_diagnostic_error") for e in ev))
    return list(d.events)


def test_turn_is_an_audio_message_and_the_transcript_is_a_diagnostic():
    events, servers = run_session(lambda n, b: (0.02, say("Okay.")), one_turn)
    committed = next(e for e in events if isinstance(e, InputCommitted))
    transcript = next(e for e in events if isinstance(e, InputTranscript))
    assert committed.item_id == transcript.item_id == "u001" and not transcript.committed
    assert transcript.extra["diagnostic"] is True and committed.extra["placeholders"] == 0
    order = [type(e).__name__ for e in events]
    assert order.index("InputCommitted") < order.index("ResponseStarted")  # the response does not wait for the ASR
    body = servers.chats[0]
    assert "chat_template_kwargs" not in body
    part = body["messages"][-1]["content"][0]
    assert part["type"] == "audio_url" and part["audio_url"]["url"].startswith("data:audio/wav;base64,")
    with wave.open(io.BytesIO(base64.b64decode(part["audio_url"]["url"].split(",", 1)[1]))) as audio:
        assert (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) == (16000, 1, 2)
        assert audio.getnframes() == servers.asr[0]["samples"]  # the span the recogniser gets


def test_input_audio_format_and_thinking_option():
    profile = {"audio_format": "input_audio", "enable_thinking": False}
    _, servers = run_session(lambda n, b: (0.02, say("Okay.")), one_turn, profile=profile)
    part = servers.chats[0]["messages"][-1]["content"][0]
    assert part["type"] == "input_audio" and part["input_audio"]["format"] == "wav"
    assert base64.b64decode(part["input_audio"]["data"])[:4] == b"RIFF"
    assert servers.chats[0]["chat_template_kwargs"] == {"enable_thinking": False}


def test_a_failed_diagnostic_is_recorded_and_the_session_goes_on():
    events, servers = run_session(lambda n, b: (0.02, say("Okay.")), one_turn, asr_status=500)
    note = next(e for e in events if isinstance(e, Notice) and e.name == "asr_diagnostic_error")
    assert note.data["item_id"] == "u001" and "HTTP 500" in note.data["error"] and REDACTED in note.data["error"]
    assert [e.status for e in events if isinstance(e, ResponseDone)] == ["completed"]


@pytest.mark.parametrize("status", [400, 500])
def test_chat_errors_that_echo_the_audio_are_redacted(status):
    echo = "data:audio/wav;base64," + "QUJD" * 40
    events, _ = run_session(lambda n, b: (0.0, status, {"error": {"message": f"bad part {echo} length"}}), one_turn)
    ended = next(e for e in events if isinstance(e, ResponseDone))
    assert ended.status == "failed" and "QUJDQUJD" not in str(ended.details) and REDACTED in str(ended.details)
    assert "QUJDQUJD" not in str(ended.failure)


def test_special_tokens_are_cleaned_from_the_reply():
    assert clean_content("<|im_start|>assistant\nSure.<|im_end|>") == "Sure." and clean_content(None) is None
    assert redact("x " + "A" * 64 + " y") == f"x {REDACTED} y" and wav_bytes(b"\x00\x00")[:4] == b"RIFF"
    llm = lambda n, b: (0.02, say("<|im_start|>assistant\nSure, opening.", call("c1", "browser_click", {})))

    async def body(d, servers):
        events = await one_turn(d, servers)
        await d.until(lambda ev: len(servers.tts) == 1)
        return events

    events, servers = run_session(llm, body)
    assert servers.tts[0]["text"] == "Sure, opening."
    assert [e.name for e in events if isinstance(e, Notice) and e.name == "special_tokens_cleaned"]
    assert next(e for e in events if isinstance(e, ResponseDone)).extra["content"] == "Sure, opening."


def test_profile_and_trial(tmp_path):
    good = {"protocol": "omni", "model": "m", "endpoint": "https://llm.example/v1", "asr_url": "http://s.example"}
    registry.validate_profile({**good, "audio_format": "input_audio"})
    with pytest.raises(ValueError):
        registry.validate_profile({**good, "audio_format": "mp3"})
    assert isinstance(registry.create_session(good), OmniSession)
    llm = lambda n, body: (0.02, say("All done now.", call("c2", "finish_task", {"answer": "done"})))
    result, servers = run_cascade_trial(tmp_path, llm, session_class=OmniSession, protocol="omni")
    assert (result.outcome, result.reason) == ("completed", "terminate")
    assert validate_trace(tmp_path / "trial" / "trace.jsonl") == []
    trace = read_trace(tmp_path / "trial" / "trace.jsonl")
    received = trace.of("input_received")[0]
    assert received["utt_ids"] == ["open0"] and received["received"] == {"first": ["open0"], "complete": ["open0"]}
    assert trace.of("input_transcript")[0]["diagnostic"] is True
    assert "received" not in trace.of("input_transcript")[0]
