"""The engine test runs a real audio pump, simulated playback and scripted session in a child process."""
import asyncio
import multiprocessing
import os
import secrets
from dataclasses import replace

import numpy as np
import pytest

from duplexcua.agents.base import BaseSession
from duplexcua.api import (AudioFormat, AudioOut, Observation, ResponseDone, ResponseStarted, SessionConfig,
                           SessionError, SessionInfo, SessionRecord, ToolCall, ToolCallEvent, ToolResult, ToolSpec,
                           Usage, text_block)
from duplexcua.audio.clips import ClipPiece, UserClip
from duplexcua.audio.track import TimelineTrack
from duplexcua.runner.events import AudioDelivered, PlaybackEnded, ResponseEnded, ToolCallIssued
from duplexcua.runner.link import At, LocalVoiceLink
from duplexcua.runner.remote import RemoteVoiceLink, VoiceLinkServer
from duplexcua.runner.tracelog import Clock

INFO = SessionInfo("test", AudioFormat(16000, 100), 24000)
CONFIG = SessionConfig("test", (ToolSpec("observe", "", {}),), None)
CALL = ToolCall("one", "observe", "{}", "response")
OBS = Observation("two", (text_block("snapshot" * 2000),))
RESULT = ToolResult("one", (text_block("ok"),))


class Session(BaseSession):
    info = INFO

    async def start(self, config):
        assert config == CONFIG
        self.ready = asyncio.Event()
        return SessionRecord("script", None, "local", notes={"pid": os.getpid()})

    async def send_audio(self, frame):
        if any(frame):
            self.ready.set()

    async def events(self):
        await self.ready.wait()
        yield ResponseStarted(0, "response")
        yield AudioOut(0, response_id="response", item_id="speech", pcm=bytes(960))
        yield ToolCallEvent(0, CALL)
        yield ResponseDone(0, response_id="response", output_items=("speech",), usage=Usage(tokens={"out": 1}))
        await asyncio.Event().wait()

    async def tool_result(self, result, observation):
        assert (result, observation) == (RESULT, OBS)
        return "acknowledged"

    async def close(self):
        return Usage(tokens={"total": 2})


def clip(name):
    assert name == "voice/sample.wav"
    return UserClip("unused", (ClipPiece(np.ones(1600) * .2, 0, 1600),), .1, 0, file=name, sha256="sample")


def serve(pipe, token):
    async def run():
        def factory(clock):
            return LocalVoiceLink(Session(), clock=clock, track=TimelineTrack())
        server = await VoiceLinkServer(factory, clip, token=token).listen()
        async with server:
            pipe.send(server.sockets[0].getsockname()[1])
            await asyncio.to_thread(pipe.recv)
    asyncio.run(run())


@pytest.fixture(scope="module")
def engine():
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    token = secrets.token_hex()
    process = ctx.Process(target=serve, args=(child, token))
    process.start()
    try:
        assert parent.poll(10)
        yield parent.recv(), token
    finally:
        parent.send("stop")
        process.join(5)
        if process.is_alive():
            process.terminate()
            process.join()
        assert process.exitcode == 0


def proxy(engine):
    port, token = engine
    return RemoteVoiceLink("127.0.0.1", port, token=token, clock=Clock(), info=INFO)


def test_engine_owns_playback_and_only_needs_clip_reference(engine):
    async def run():
        link = proxy(engine)
        record = await link.start(CONFIG)
        assert record.notes["pid"] != os.getpid()
        link.clock.start()
        events, ticks = [], []
        link.open(events.append, ticks.append)
        # There are no samples in the host reference. Only the engine can obtain the audio.
        ref = UserClip("line", (), .1, 0, file="voice/sample.wav", sha256="sample")
        assert (await link.play(ref, At(0))).utt_id == "line"
        async with asyncio.timeout(3):
            while not any(isinstance(e, PlaybackEnded) for e in events):
                await asyncio.sleep(.01)
        assert any(isinstance(e, AudioDelivered) and "line" in e.completed for e in events)
        assert any(isinstance(e, ToolCallIssued) and e.call == CALL for e in events)
        assert any(isinstance(e, ResponseEnded) and e.usage.tokens == {"out": 1} for e in events)
        assert ticks and all(e.src["clock"] == "engine_monotonic" and e.src["uncertainty_s"] >= 0 for e in events)
        assert all(abs(e.t - (e.src["raw_t"] - link.offset - link.clock.t0)) < .001 for e in events)
        assert link.activity().calls_open == 1
        assert await link.tool_result(RESULT, OBS) == "acknowledged"
        assert link.activity().calls_open == 0
        link.hold()
        link.conclude()
        await link.freeze()
        assert (await link.close()).tokens == {"total": 2}
        assert link._receiver.done() and link._refresh.done()
    asyncio.run(run())


def test_bad_token_or_wrong_protocol_closes_connection(engine):
    async def run():
        link = proxy((engine[0], "incorrect"))
        with pytest.raises(SessionError):
            await link.start(CONFIG)
        link = proxy(engine)
        link.info = replace(INFO, protocol="different")
        with pytest.raises(SessionError, match="configuration mismatch"):
            await link.start(CONFIG)
        assert link._receiver.done()
    asyncio.run(run())


def test_digest_mismatch_is_terminal(engine):
    async def run():
        link = proxy(engine)
        await link.start(CONFIG)
        link.clock.start()
        link.open(lambda ev: None)
        with pytest.raises(SessionError) as error:
            await link.play(replace(clip("voice/sample.wav"), sha256="wrong"), At(0))
        assert error.value.kind == "client"
        with pytest.raises(SessionError):
            await link.close()
    asyncio.run(run())


def test_blocked_delivery_does_not_serialize_playback_or_metering():
    from duplexcua.api import ClockSync, SpeechSpan, VoiceLink

    async def run():
        blocked, release = asyncio.Event(), asyncio.Event()
        order = []

        class MeteredLink(LocalVoiceLink):
            async def tool_result(self, *args, **kwargs):
                blocked.set()
                await release.wait()
                return "acknowledged"

            async def suppress(self, role):
                order.append(role)

            async def play(self, user_clip, schedule):
                order.append(user_clip.utt_id)
                return await super().play(user_clip, schedule)

            def uncommitted_input(self):
                return ["pending"]

            def speech_owed(self, response_id):
                return response_id == "response"

            def connection_seconds(self):
                return 2.5

            def speech_spans(self):
                return [SpeechSpan(4, .5, .8)]

        def factory(clock):
            link = MeteredLink(Session(), clock=clock, track=TimelineTrack())
            assert isinstance(link, VoiceLink)
            return link

        server = await VoiceLinkServer(factory, clip, token="test").listen()
        async with server:
            link = proxy((server.sockets[0].getsockname()[1], "test"))
            assert isinstance(link, VoiceLink) and isinstance(link, ClockSync)
            await link.start(CONFIG)
            assert link.connection_seconds() == 2.5
            link.clock.start()
            link.open(lambda ev: None)
            task = asyncio.create_task(link.tool_result(RESULT, OBS))
            async with asyncio.timeout(2):
                await blocked.wait()
                await link.suppress("reminder")
                await link.play(clip("voice/sample.wav"), At(0))
                await link._sync(1)
                while not link.speech_owed("response"):
                    await asyncio.sleep(.01)
            assert not task.done() and order == ["reminder", "unused"]
            assert link.uncommitted_input() == ["pending"]
            assert link.speech_spans()[0].start_t == pytest.approx(.5, abs=.01)
            release.set()
            assert await task == "acknowledged"
            await link.freeze()
            await link.close()
    asyncio.run(run())


def test_host_callback_exception_survives_receive_task(engine):
    async def run():
        link = proxy(engine)
        await link.start(CONFIG)
        link.clock.start()
        problem = RuntimeError("host listener failed")
        def tick(now):
            raise problem
        events = []
        link.open(events.append, tick)
        await asyncio.wait_for(link._receiver, 3)
        assert events[-1].error is problem
        with pytest.raises(RuntimeError) as caught:
            await link.freeze()
        assert caught.value is problem
        await link.close()
    asyncio.run(run())


def test_engine_exception_exports_only_frame_locations():
    async def run():
        class Broken(Session):
            async def tool_result(self, *args, **kwargs):
                raise RuntimeError("sample-private-value")

        def factory(clock):
            return LocalVoiceLink(Broken(), clock=clock, track=TimelineTrack())

        server = await VoiceLinkServer(factory, clip, token="test").listen()
        async with server:
            link = proxy((server.sockets[0].getsockname()[1], "test"))
            await link.start(CONFIG)
            link.clock.start()
            link.open(lambda ev: None)
            with pytest.raises(SessionError) as caught:
                await link.tool_result(RESULT, OBS)
            assert caught.value.kind == "client"
            frames = caught.value.details["engine_frames"]
            assert "test_remote_link.py" in frames[-1] and " in tool_result" in frames[-1]
            assert "sample-private-value" not in repr(caught.value.details)
            with pytest.raises(SessionError):
                await link.close()
    asyncio.run(run())
