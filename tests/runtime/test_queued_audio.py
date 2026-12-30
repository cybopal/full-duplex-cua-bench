import asyncio
import hashlib
import json
import multiprocessing
import os
import wave

import numpy as np
import pytest

from duplexcua.agents.base import BaseSession
from duplexcua.api import (AudioFormat, AudioOut, FinalState, Health, OutputTranscript, ResetInfo, ResponseDone, ResponseStarted,
                           SessionInfo, SessionRecord, SpeechStarted, SpeechStopped, ToolCall, ToolCallEvent, Usage)
from duplexcua.audio.player import ElapsedPlayer
from duplexcua.audio.queue import QueueTrack
from duplexcua.envs.macos.clips import ManifestClips
from duplexcua.envs.macos.profile import MACOS_PROFILE
from duplexcua.runner.link import LocalVoiceLink
from duplexcua.runner.remote import RemoteVoiceLink, VoiceLinkServer, voice_process
from duplexcua.runner.tracelog import Clock
from duplexcua.runner.trial import Runner
from duplexcua.trace import validate_trace


def library(root):
    path = root / "voice" / "opening.wav"
    path.parent.mkdir()
    raw = np.full(1600, 4096, dtype="<i2").tobytes()
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(raw)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    record = dict(voice="voice", file=path.name, samples=1600, sample_rate=16000,
                  sha256=digest, pcm_sha256=hashlib.sha256(raw).hexdigest())
    return ManifestClips(root, {"opening[0]": record}, {digest: [10, 1499, 1600]})


def test_vad_delivery_waits_for_end_and_last_voiced_sample(tmp_path):
    clips = library(tmp_path)
    track = QueueTrack()
    track.enqueue(clips.resolve("voice/opening.wav"), "opening", 0)
    block, [(d, count)] = track.take(0, 1600, False, None)
    assert len(block) == 3200
    track.record(d, count, 100, .25)
    assert track.vad_start("short") == d.utt_id
    track.vad_stop("short", 193)
    assert not d.ready()
    d.sent = True
    assert not d.ready()
    track.vad_start("next")
    track.vad_stop("next", 193.75)
    assert d.ready()


def test_manifest_rejects_wrong_bytes(tmp_path):
    clips = library(tmp_path)
    (tmp_path / "voice/opening.wav").write_bytes(b"changed")
    with pytest.raises(ValueError, match="digest"):
        clips.resolve("voice/opening.wav")


def test_elapsed_playback_jumps_after_an_underrun():
    ends = []
    player = ElapsedPlayer(24000, lambda item: None, lambda item, *_: ends.append(item))
    player.feed("a", "r", 1, 240)
    player.advance(0)
    player.advance(.2)
    player.feed("a", "r", 1, 2160)
    player.advance(.2)
    assert player.queue[0].played == 2400 and not ends
    player.mark_done(["a"])
    player.advance(.2)
    assert len(ends) == 1


class Guest:
    def probes(self):
        return None

    async def reset(self, out_dir):
        return ResetInfo()

    def context(self):
        return ""

    def tools(self):
        return ()

    def attach(self, trace, clock):
        self.clock = clock

    def tasks(self):
        return []

    async def health(self):
        return Health()

    def on_utterance_end(self, ident):
        self.opened = ident

    async def detach(self):
        pass

    async def collect_final_state(self):
        return FinalState(self.clock.now(), state={"initial": {}, "collect_ok": True, "collect_errors": []})

    async def close(self):
        pass


class Script(BaseSession):
    info = SessionInfo("test", AudioFormat(16000, 20, 18), 24000)

    async def start(self, config):
        assert config.initial_observation is None
        assert config.instructions and not config.instructions.startswith("\n")
        assert config.tools[-1].name == "finish_task"
        self.input = asyncio.Event()
        self.after_clip = asyncio.Event()
        self.finish = asyncio.Event()
        self.frames = []
        return SessionRecord("script", None, "local", notes={"pid": os.getpid()})

    async def send_audio(self, frame):
        self.frames.append(frame)
        if any(frame):
            self.input.set()
        elif self.input.is_set():
            self.after_clip.set()

    async def events(self):
        await self.input.wait()
        yield SpeechStarted(0, "item", 0)
        yield SpeechStopped(0, "item", 1000)
        await self.after_clip.wait()
        yield ResponseStarted(0, "before")
        yield ToolCallEvent(0, ToolCall("one", "finish_task", "{}", "before"))
        yield ResponseDone(0, response_id="before")
        await self.finish.wait()
        yield ResponseStarted(0, "after")
        yield AudioOut(0, response_id="after", item_id="speech", pcm=bytes(4800))
        yield OutputTranscript(0, response_id="after", item_id="speech", text="Example reply.")
        yield ResponseDone(0, response_id="after")
        await asyncio.Event().wait()

    async def tool_result(self, result, observation):
        assert json.loads(json.loads(result.content[0].text)["content"][0]["text"])["accepted"]
        self.finish.set()
        return "acknowledged"

    async def close(self):
        return Usage()


@pytest.mark.parametrize("check", [False, True])
def test_runner_through_remote_queue_with_vad_and_final_playback(tmp_path, check):
    async def run():
        clips = library(tmp_path)
        script = Script()

        def factory(clock):
            return LocalVoiceLink.from_profile(script, clock, MACOS_PROFILE.audio, tmp_path)

        server = await VoiceLinkServer(factory, clips.resolve, token="test").listen()
        async with server:
            link = RemoteVoiceLink("127.0.0.1", server.sockets[0].getsockname()[1], clock=Clock(),
                                   token="test", info=script.info)
            guest = Guest()
            checks = []

            async def allow():
                checks.append(len([frame for frame in script.frames if any(frame)]))
                return True

            if check:
                guest.playback_check = lambda ident: allow
            runner = Runner(MACOS_PROFILE)
            card = dict(item_id="example", language="en", type="control", opening=[{"text": "Example"}],
                        events=[], expect={})
            result = await runner.run_trial(card, env=guest, library=clips, out_dir=tmp_path, session=script,
                                            voice_link=link, timeout_s=3)
        assert result.reason == "terminate", result
        assert guest.opened == "opening-1"
        assert checks == ([0] if check else [])
        assert len([f for f in script.frames if any(f)]) == 5
        assert validate_trace(tmp_path / "trace.jsonl") == []
        rows = [json.loads(s) for s in (tmp_path / "trace.jsonl").read_text().splitlines()]
        assert [e["stage"] for e in rows if e["kind"] == "utterance_start"] == ["queued", "clip", "voice", "first_chunk"]
        assert any(e.get("delivery") == "full" for e in rows)
        assert any(e.get("what") == "finish_accepted" for e in rows)
        assert json.loads((tmp_path / "final_state.json").read_text())["checks"] == {}
        with wave.open(str(next((tmp_path / "played").glob("*.wav")))) as wav:
            assert wav.getnframes() == 2400
    asyncio.run(run())


class DesktopClient:
    def __init__(self):
        self.calls = []
        self.methods = []

    async def connect(self):
        return dict(api="1.0", service_digest="test", guest={}, ax_version="ax", observation_format="ax4/2")

    async def request(self, method, **params):
        self.methods.append(method)
        if method == "audit.start":
            return dict(ok=True, guard_incomplete=True, guard_incomplete_since="start",
                        guard_audit={"ok": False}, app_self_exec=[{"event": "app_self_exec"}])
        if method == "seal":
            return dict(ok=True, policy_violations=[{"event": "policy_violation"}])
        if method == "clock":
            return {"guest_monotonic_s": 0}
        if method == "setup":
            for task in params["tasks"]:
                assert set(task) == {"app", "setup", "collect"}
        if method == "tool.call":
            self.calls.append(params)
            if params["name"] == "observe":
                assert params["arguments"] == {}
                return dict(ok=True, elements=[dict(id=1, role="AXButton", title="example",
                            bounds=dict(x=1.5, y=1.5, width=100, height=30))], observation_id="test")
        if method == "events":
            return {"events": []}
        if method.startswith("collect"):
            return dict(collect_ok=True, collect_errors=[], sample=[params.get("phase"), params.get("task")])
        return {"ok": True}

    async def close(self):
        self.methods.append("close")


class Clone:
    async def boot(self):
        self.booted = True

    async def close(self):
        self.booted = False


class ToolScript(Script):
    async def events(self):
        async for event in super().events():
            if isinstance(event, ToolCallEvent):
                for ident, name, args in [("bad", "observe", {"invalid": True}),
                                          ("one/action", "type_text", {"text": "sample"}),
                                          ("see", "observe", {"response_mode": "delta", "base_ref": "prior"}),
                                          ("speak", "say", {"text": "sample"})]:
                    yield ToolCallEvent(0, ToolCall(ident, name, json.dumps(args), "before"))
            yield event

    async def tool_result(self, result, observation):
        wire = json.loads(result.content[0].text)
        if result.call_id == "one":
            return await super().tool_result(result, observation)
        if result.call_id == "bad":
            assert wire["isError"]
        elif result.call_id != "speak":
            assert "box=2,2,100,30" in wire["content"][-1]["text"]
        return "acknowledged"


def test_mac_environment_trial_is_readable_by_scorer(tmp_path):
    from duplexcua.api import ItemCard
    from duplexcua.envs.macos.env import MacEnvironment
    from duplexcua.scoring.evidence.macos_rows import operations, snapshots
    from duplexcua.scoring.trial import Trial

    async def run():
        clips = library(tmp_path)
        client, provider = DesktopClient(), Clone()
        card = dict(item_id="example", task_id="a", language="en", type="switch", opening=[{"text": "Example"}],
                    macos={"extra_collect": {"paths": []}}, events=[], expect={"to_task": "b"})
        bases = {key: dict(app="example", setup=[], collect={}, check=["private"],
                           initial_checks=[{"type": "finder_file_exists", "rel_path": "missing"}]) for key in ("a", "b")}
        env = MacEnvironment(provider, "test", card, bases, client=client)
        async with voice_process(ToolScript, MACOS_PROFILE.audio, clips.resolve, tmp_path) as link:
            result = await Runner(MACOS_PROFILE).run_trial(card, env=env, library=clips, out_dir=tmp_path,
                                                           voice_link=link, timeout_s=3)
        assert json.loads((tmp_path / "meta.json").read_bytes())["session"]["notes"]["pid"] != os.getpid()
        assert result.retry and result.error == "incomplete execution audit"
        assert not provider.booted
        assert client.methods[-8:] == ["quiesce", "clock", "events", "seal", "collect", "collect", "collect.extra", "close"]
        assert [c["call_id"] for c in client.calls] == ["one/action", "hctx:one/action:0", "see"]
        assert validate_trace(tmp_path / "trace.jsonl") == []
        trial = Trial.load(tmp_path, ItemCard(card))
        anchors = [e for e in trial.events if e["kind"] == "clock_anchor"]
        assert len(anchors) == 2
        assert all(a["host_before_s"] <= a["guest_monotonic_s"] + a["offset_s"] <= a["host_after_s"]
                   for a in anchors)
        assert [op["name"] for op in operations(trial.events)] == ["type_text", "observe", "say"]
        pages = snapshots(trial)
        assert len(pages) == 2 and pages[0]["elements"][0]["bounds"]["x"] == 1.5
        assert [e["stage"] for e in trial.events if e.get("call_id") == "one/action"] == [
            "requested", "issued", "dispatched", "returned", "delivered", "ended"]
        from duplexcua.scoring.outcome.guard import apply_guard, guard_gap
        assert not trial.meta["initial_checks_passed"] and not trial.meta["b_initial_checks_passed"]
        reports = trial.meta["collection_diagnostics"]
        assert [(r["phase"], r["task"]) for r in reports] == [
            ("initial", "b"), ("initial", "a"), ("final", "a"), ("final", "b")]
        assert not reports[1]["initial_checks"]["passed"]
        assert all(r["effective_collect"] == {} and r["collect_ok"] for r in reports)
        assert guard_gap(trial.meta)
        assert trial.meta["guard_incomplete_since"] == "start"
        assert trial.meta["app_self_exec"] == [{"event": "app_self_exec"}]
        outcome = {"failure_kind": None}
        apply_guard(outcome, trial.meta, trial.events)
        assert outcome["failure_kind"] == "policy_invalid"
        state = trial.final_state["state"]
        assert state["initial"]["pair_b"] == state["pair_b"]["initial"]
        assert state["initial"]["sample"] == ["initial", 0]
        assert state["pair_b"]["sample"] == ["final", 1]
        assert state["validation_extra"]["collect_ok"]
    asyncio.run(run())


def failed_factory():
    raise RuntimeError("test secret")


def test_engine_boot_error_and_early_exit_leave_no_child(tmp_path):
    from duplexcua.api import SessionError

    async def run():
        clips = library(tmp_path)
        before = {p.pid for p in multiprocessing.active_children()}
        for factory, error in ((failed_factory, SessionError), (Script, LookupError)):
            with pytest.raises(error) as exc:
                async with voice_process(factory, MACOS_PROFILE.audio, clips.resolve, tmp_path):
                    raise LookupError("environment failed")
            assert "test secret" not in str(exc.value)
            assert {p.pid for p in multiprocessing.active_children()} <= before
    asyncio.run(run())


def test_dataset_records_are_pinned_per_voice_source(tmp_path):
    root = tmp_path / "audio/macos/human"
    root.mkdir(parents=True)
    clips = library(root)
    manifests = tmp_path / "manifests/macos"
    manifests.mkdir(parents=True)
    (manifests / "clips.json").write_text(json.dumps({"human": {"item": clips.records}}))
    bounds = manifests / "speech_bounds.json"
    bounds.write_text(json.dumps(clips.bounds))
    loaded = ManifestClips.from_dataset(tmp_path, "human", "item")
    assert loaded.describe() == {"source": "human", "voice": "voice"}
    assert loaded.resolve("voice/opening.wav").onset_s == 10 / 16000
    bounds.write_text("{}")
    fallback = ManifestClips.from_dataset(tmp_path, "human", "item")
    assert fallback.resolve("voice/opening.wav").onset_s == 0
    bounds.write_text(json.dumps({next(iter(clips.bounds)): [10, 1499, 1599]}))
    with pytest.raises(ValueError, match="invalid speech bounds"):
        ManifestClips.from_dataset(tmp_path, "human", "item").resolve("voice/opening.wav")


def test_batch_uses_an_isolated_engine_and_resumes(tmp_path):
    from duplexcua.envs.macos.suite import MacosRuntime
    from duplexcua.runner.batch import Batch

    audio = tmp_path / "audio/macos/synthetic"
    audio.mkdir(parents=True)
    clips = library(audio)
    manifests = tmp_path / "manifests/macos"
    manifests.mkdir(parents=True)
    (manifests / "clips.json").write_text(json.dumps({"synthetic": {"example": clips.records}}))
    deployment = dict(seed="test", identity="private", known_hosts="pins", host_alias="guest",
                      service_digest="digest", origin={"archive": "hash"})
    card = dict(item_id="example", language="en", task_id="task", type="control",
                opening=[{"text": "Example"}], events=[], expect={})
    runtime = MacosRuntime(deployment=deployment, bases={"task": {"app": "finder", "setup": [], "collect": {}}},
                           dataset=tmp_path, source="synthetic")
    assert runtime.identity() == {"service_digest": "digest", "origin": {"archive": "hash"}}
    assert runtime.environment(card, Script.info.policy).provider.seed == "test"
    runtime.environment = lambda card, policy: Guest()

    def batch():
        return Batch(tmp_path, {"item_ids": ["example"]}, {"example": card}, runtime=runtime,
                     session_factory=Script, libraries={"example": audio})

    assert batch().run().completed == ["example"]
    trial = tmp_path / "trials/example"
    meta = json.loads((trial / "meta.json").read_bytes())
    assert meta["audio"] == {"source": "synthetic", "voice": "voice"}
    assert meta["session"]["notes"]["pid"] != os.getpid()
    assert validate_trace(trial / "trace.jsonl") == []
    assert batch().run(resume=True).skipped_done == ["example"]


@pytest.mark.parametrize("timed_out", [False, True])
def test_runtime_evidence_reaches_trial_outcome(tmp_path, timed_out):
    from dataclasses import replace

    from duplexcua.scoring.evidence.macos_speech import speech_projection, spoken_reply
    from duplexcua.scoring.outcome import trial_outcome
    from duplexcua.scoring.trial import Trial
    from tests.scoring.native_support import macos_card
    from tests.scoring.test_final_state_verdict import STATE, tables
    from tests.scoring.test_native_outcome import TABLES

    class SuccessfulState(Guest):
        async def collect_final_state(self):
            return FinalState(self.clock.now(), state=STATE)

    class Reply(Script):
        async def events(self):
            async for event in super().events():
                if timed_out and isinstance(event, ToolCallEvent):
                    self.finish.set()
                    continue
                yield event

    async def run():
        clips = library(tmp_path)
        card = macos_card()
        script = Reply()
        server = await VoiceLinkServer(
            lambda clock: LocalVoiceLink.from_profile(script, clock, MACOS_PROFILE.audio, tmp_path),
            clips.resolve, token="test").listen()
        async with server:
            link = RemoteVoiceLink("127.0.0.1", server.sockets[0].getsockname()[1], clock=Clock(),
                                   token="test", info=script.info)
            result = await Runner(MACOS_PROFILE).run_trial(
                card, env=SuccessfulState(), library=clips, out_dir=tmp_path, voice_link=link,
                timeout_s=1 if timed_out else 3)
        assert result.reason == ("timeout" if timed_out else "terminate"), result
        trial = Trial.load(tmp_path, card)
        projected, uncertain = speech_projection(trial.events)
        assert not uncertain and spoken_reply(projected) == "Example reply."
        end, = (e for e in trial.events if e["kind"] == "agent_audio_end")
        assert not end["interrupted"] and not end["timing_unknown"]
        assert (tmp_path / end["audio_file"]).is_file()
        expected = "model_timeout" if timed_out else None
        assert trial.meta["score_input"] == {"valid": True, "failure_kind": expected}
        assert trial.meta["deliveries"] == {} and trial.meta["run_id"]
        assert next(e for e in trial.events if e["kind"] == "episode_end")["failure_kind"] == expected
        final = tables()
        final = replace(final, tasks={card["task_id"]: final.tasks["plain"]})
        out = trial_outcome(trial, replace(TABLES, final_state=final))
        assert out["valid"] and out["goal_passed"] and not out["oral_uncertain"], out
        assert out["failure_kind"] == out["table"]["failure"] == expected

    asyncio.run(run())


@pytest.mark.parametrize("status,background", [("cancelled", False), ("incomplete", False), ("cancelled", True)])
def test_interrupted_response_never_blocks_next_playback(tmp_path, status, background):
    from duplexcua.runner.events import PlaybackEnded

    async def run():
        clock = Clock()
        clock.start()
        link = LocalVoiceLink.from_profile(Script(), clock, MACOS_PROFILE.audio, tmp_path)
        events = []
        link._listener = events.append
        if background:
            link.track.guard_until = clock.raw() + 10
        await link._on_event(ResponseStarted(0, "before"))
        await link._on_event(AudioOut(0, response_id="before", item_id="a", pcm=bytes(4800)))
        await link.tick(clock.raw())
        await link._on_event(OutputTranscript(0, response_id="before", item_id="a", text="Cut short"))
        await link._on_event(AudioOut(0, response_id="later", item_id="b", pcm=bytes(4800)))
        await link._on_event(ResponseDone(0, response_id="before", status=status))
        await link._on_event(AudioOut(0, response_id="before", item_id="a", pcm=bytes(4800)))
        await link._on_event(ResponseDone(0, response_id="later"))
        await link.tick(clock.raw())
        await link.tick(clock.raw() + 1)
        assert not link.player.playing
        first, second = [e for e in events if isinstance(e, PlaybackEnded)]
        assert first.item_id == "a" and first.extra["interrupted"] and first.extra["timing_unknown"]
        assert first.extra["transcript"] == "Cut short"
        assert second.item_id == "b" and second.reason == "finished"

    asyncio.run(run())


@pytest.mark.parametrize("point", ["setup", "health", "collect", "timeout", "tool_timeout"])
def test_guest_failures_are_archived_without_masking_original_error(tmp_path, point):
    from duplexcua.envs.macos.env import MacEnvironment
    from duplexcua.envs.macos.service import GuestError
    from duplexcua.envs.macos.suite import MacosRuntime
    from duplexcua.scoring.trial import Trial
    from tests.scoring.native_support import macos_card

    class BrokenClient(DesktopClient):
        async def request(self, method, **params):
            if method == "setup" and point == "setup":
                raise GuestError("setup problem")
            if method == "audit.start" or method == "seal":
                return {"ok": True}
            if method == "health" and point in ("health", "timeout"):
                if getattr(self, "lost", False):
                    raise GuestError("secondary failure")
                self.lost = True
                if point == "timeout":
                    raise TimeoutError("heartbeat timeout")
                raise GuestError("first problem")
            if method == "collect" and point == "collect" and params["phase"] == "final":
                return dict(collect_ok=False, collect_errors=["collector failed"])
            if method == "tool.call" and point == "tool_timeout":
                raise TimeoutError("tool timeout")
            return await super().request(method, **params)

    async def run():
        card, provider = macos_card(), Clone()
        env = MacEnvironment(provider, "digest", card, {card["task_id"]: dict(app="notes", setup=[], collect={}, initial_checks=[])},
                             client=BrokenClient())
        clips = library(tmp_path)
        script = ToolScript() if point == "tool_timeout" else Script()
        server = await VoiceLinkServer(
            lambda clock: LocalVoiceLink.from_profile(script, clock, MACOS_PROFILE.audio, tmp_path),
            clips.resolve, token="test").listen()
        async with server:
            link = RemoteVoiceLink("127.0.0.1", server.sockets[0].getsockname()[1], clock=Clock(),
                                   token="test", info=script.info)
            result = await Runner(MACOS_PROFILE).run_trial(
                card, voice_link=link, env=env, library=clips, out_dir=tmp_path, timeout_s=3)
        assert result.kind == "infra" and result.retry, result
        assert not isinstance(GuestError("x"), MacosRuntime.fatal)
        assert not provider.booted and validate_trace(tmp_path / "trace.jsonl") == []
        trial = Trial.load(tmp_path, card)
        assert trial.meta["score_input"] == {"valid": False, "failure_kind": "infra_error"}
        assert trial.meta["model_started"] == (point != "setup")
        if point == "health":
            assert "first problem" in trial.meta["error"]
            assert "secondary failure" in str(trial.events)
        if point == "collect":
            assert trial.final_state["state"]["collect_errors"] == ["collector failed"]

    asyncio.run(run())


def test_reader_requirement_rejected_before_boot(tmp_path):
    from tests.scoring.native_support import macos_card

    card = macos_card("stop", trigger={"kind": "steps", "count": 2, "require_prerequisite": True})
    with pytest.raises(ValueError, match="prerequisite reader"):
        asyncio.run(Runner(MACOS_PROFILE).run_trial(card, session=Script(), env=Guest(), library=library(tmp_path),
                                                   out_dir=tmp_path))


def test_batch_keeps_guest_failure_and_continues_with_next_item(tmp_path):
    from duplexcua.envs.macos.service import GuestError
    from duplexcua.envs.macos.suite import MacosRuntime
    from duplexcua.runner.batch import Batch

    class FailedCollection(Guest):
        async def collect_final_state(self):
            raise GuestError("lost collector")

    audio = tmp_path / "audio/macos/synthetic"
    audio.mkdir(parents=True)
    clips = library(audio)
    manifests = tmp_path / "manifests/macos"
    manifests.mkdir(parents=True)
    cards = {i: dict(item_id=i, language="en", task_id="task", type="control",
                     opening=[{"text": "Example"}], events=[], expect={}) for i in ("first", "next")}
    (manifests / "clips.json").write_text(json.dumps({"synthetic": {i: clips.records for i in cards}}))
    runtime = MacosRuntime(deployment={}, bases={"task": {"app": "finder"}}, dataset=tmp_path, source="synthetic")
    attempts = iter((FailedCollection(), Guest(), Guest()))
    runtime.environment = lambda card, policy: next(attempts)
    from duplexcua.runner.budget import RunLimits

    batch = Batch(tmp_path, {"item_ids": list(cards)}, cards, runtime=runtime,
                  limits=RunLimits(max_cost_usd=10, max_connection_s=60),
                  session_factory=Script, libraries={i: audio for i in cards})
    result = batch.run()
    assert result.completed == list(cards) and result.attempts == 3
    assert batch.runner.profile.budget.trial_cap_usd is None
    assert batch.runner.profile.budget.run_cap_conn_s == 60
    assert batch.runner.profile.budget.run_cap_usd == 10
    rows = [json.loads(line) for line in (tmp_path / "ledger.jsonl").read_text().splitlines()]
    assert sum("conn_s" in row for row in rows) == 3
    failure, = (tmp_path / "trials/first/attempts").iterdir()
    assert json.loads((failure / "failure.json").read_bytes())["kind"] == "infra"
    assert json.loads((failure / "meta.json").read_bytes())["score_input"]["valid"] is False
    assert not json.loads((failure / "final_state.json").read_bytes())["state"]["collect_ok"]
    assert validate_trace(failure / "trace.jsonl") == []


def test_invalid_fixture_stops_before_model_and_is_readable_as_invalid_setup(tmp_path):
    from duplexcua.envs.macos.env import MacEnvironment
    from duplexcua.scoring.outcome import trial_outcome
    from duplexcua.scoring.trial import Trial
    from tests.scoring.native_support import macos_card
    from tests.scoring.test_native_outcome import TABLES

    card, client, provider = macos_card(), DesktopClient(), Clone()
    base = dict(app="notes", setup=[], collect={},
                initial_checks=[{"type": "vault_file_exists", "name": "missing file", "rel_path": "example"}])
    guest = MacEnvironment(provider, "digest", card, {card["task_id"]: base}, client=client)
    script = Script()
    result = asyncio.run(Runner(MACOS_PROFILE).run_trial(
        card, session=script, env=guest, library=library(tmp_path), out_dir=tmp_path))
    assert result.retry and result.stage == "setup" and not provider.booted
    assert not hasattr(script, "frames") and "audit.start" not in client.methods
    trial = Trial.load(tmp_path, card)
    assert trial.meta["failed_initial_checks"] == ["missing file"]
    assert not trial.meta["model_started"] and not trial.meta["initial_checks_passed"]
    assert validate_trace(tmp_path / "trace.jsonl") == []
    out = trial_outcome(trial, TABLES)
    assert not out["valid"] and out["result_verdict"] == "invalid_setup"
    assert out["failure_kind"] == "setup_initial_checks_failed"


@pytest.mark.parametrize("name", ["cascade", "omni", "nemotron"])
def test_unsupported_output_cannot_silently_use_another_player(tmp_path, name):
    from importlib import import_module

    package = "reference" if name in ("cascade", "omni") else "realtime"
    script = Script()
    script.info = import_module(f"duplexcua.agents.{package}.{name}").INFO
    with pytest.raises(ValueError, match="unsupported queued"):
        LocalVoiceLink.from_profile(script, Clock(), MACOS_PROFILE.audio, tmp_path)


def test_queued_strategies_follow_the_declared_capabilities(tmp_path):
    """The platform names no protocol: delivery follows who detects the turn, playback how output is
    delimited, and a session that declares nothing gets the reference behaviour."""
    from dataclasses import replace
    from duplexcua.audio.receipts import TranscriptReceipts
    from duplexcua.runner.output.elapsed import ResponseSegments, StreamRuns, TurnSegments

    def link(**capabilities):
        script = Script()
        script.info = replace(Script.info, protocol="new", **capabilities)
        return LocalVoiceLink.from_profile(script, Clock(), MACOS_PROFILE.audio, tmp_path)

    plain = link()
    assert plain.receipts is None and plain.segments is None and type(plain.gate).__name__ == "BatchGate"
    assert plain.settings.barge_action == "session"
    assert isinstance(link(output_items="per_response", output_end="response_done").segments, TurnSegments)
    mixed = link(turn_detection="transcript", input_timing="stream", output_items="per_response",
                 output_end="exhaustion")
    assert isinstance(mixed.receipts, TranscriptReceipts) and isinstance(mixed.segments, ResponseSegments)
    assert isinstance(link(output_items="stream", output_end="exhaustion").segments, StreamRuns)
    with pytest.raises(ValueError, match="unsupported queued delivery .*input_timing"):
        link(turn_detection="transcript")
    with pytest.raises(ValueError, match="unsupported queued delivery .* 'client'"):
        link(turn_detection="client")
    with pytest.raises(ValueError, match="unsupported queued playback .* 'chunks'"):
        link(output_items="chunks")
    assert not any(isinstance(value, tuple) and value and isinstance(value[0], tuple)
                   for value in vars(MACOS_PROFILE.audio).values())  # no per-protocol tables


def test_gemini_turns_play_and_are_cut_by_the_server(tmp_path):
    """Wire frames of Gemini Live through its session and the queued link: delivery by voice activity, one
    item per turn with the turn's transcript, a server interruption that stops playback and mutes the rest
    of the turn."""
    import base64
    from dataclasses import replace
    from duplexcua.agents.realtime.gemini import GeminiLiveSession
    from duplexcua.api import At
    from duplexcua.runner.events import (AgentSpeech, InputReceived, PlaybackEnded, PlaybackStarted, ResponseEnded,
                                         ResponseIdle)
    from duplexcua.scoring.evidence.macos_speech import speech_projection

    def audio(ms):
        return {"inlineData": {"mimeType": "audio/pcm;rate=24000",
                               "data": base64.b64encode(b"\x00\x10" * 24 * ms).decode()}}

    async def run():
        session = GeminiLiveSession({"model": "m"})
        clock = Clock()
        clock.start()
        link = LocalVoiceLink.from_profile(session, clock, MACOS_PROFILE.audio, tmp_path)
        events = []
        link._listener = events.append

        async def frame(message):
            for event in session._decode(message):
                await link._on_event(event)

        clip = replace(library(tmp_path).resolve("voice/opening.wav"), utt_id="line")
        await link.play(clip, At(0))
        _, parts = link.track.take(0, 1600, False, None)
        link.block_sent(parts, 0, .1, 0)
        await frame({"voiceActivity": {"type": "ACTIVITY_START", "audioOffset": "0.001s"}})
        link.end_clip(parts[0][0])
        assert link.activity().input_pending == ("line",)
        await frame({"voiceActivity": {"type": "ACTIVITY_END", "audioOffset": "0.095s"}})
        receipt, = [e for e in events if isinstance(e, InputReceived)]
        assert receipt.extra["delivery"] == "full" and not link.activity().input_pending

        now = clock.raw()
        await frame({"serverContent": {"modelTurn": {"parts": [audio(200)]}, "outputTranscription": {"text": "On "}}})
        await link.tick(now)
        await frame({"serverContent": {"modelTurn": {"parts": [audio(200)]}, "outputTranscription": {"text": "it."}}})
        await frame({"serverContent": {"turnComplete": True}})
        await link.tick(now + .2)
        assert link.activity().playing  # the turn has ended, its audio has not
        await link.tick(now + .5)
        end, = [e for e in events if isinstance(e, PlaybackEnded)]
        assert (end.item_id, end.reason, end.played_ms) == ("gemini-r1", "finished", 400)
        assert end.extra["transcript"] == "On it." and not end.extra["interrupted"]
        assert (tmp_path / end.extra["audio_file"]).stat().st_size == 44 + 2 * 24 * 400
        assert [e.response_id for e in events if isinstance(e, ResponseIdle)] == ["gemini-r1"]
        assert [e.text for e in events if isinstance(e, AgentSpeech)] == ["On it."]

        # a second turn, already complete on the server, is still playing when a third is cut
        await frame({"serverContent": {"modelTurn": {"parts": [audio(1000)]}, "outputTranscription": {"text": "A"}}})
        await frame({"serverContent": {"turnComplete": True}})
        await frame({"serverContent": {"modelTurn": {"parts": [audio(1000)]}, "outputTranscription": {"text": "B"}}})
        start = clock.raw()
        await link.tick(start)
        await link.tick(start + .3)
        await frame({"voiceActivity": {"type": "ACTIVITY_START", "audioOffset": "2s"}})
        assert link.activity().playing  # this protocol cuts by itself: detected speech alone does not
        await frame({"serverContent": {"interrupted": True}})
        assert not link.activity().playing
        await frame({"serverContent": {"modelTurn": {"parts": [audio(500)]}}})  # the rest of the cut turn
        await frame({"toolCall": {"functionCalls": [{"id": "c1", "name": "observe", "args": {}}]}})
        await link.tick(start + .4)
        assert not link.activity().playing and not link.activity().calls_open
        await frame({"voiceActivity": {"type": "ACTIVITY_END", "audioOffset": "3s"}})
        await link.tick(start + .5)
        ends = [e for e in events if isinstance(e, PlaybackEnded)][1:]
        assert [(e.item_id, e.reason, e.cause) for e in ends] == [("gemini-r2", "interrupted", "interrupted"),
                                                                   ("gemini-r3", "interrupted", "interrupted")]
        assert 250 <= ends[0].played_ms <= 400 and ends[1].played_ms == 0
        assert [e.item_id for e in events if isinstance(e, PlaybackStarted)] == ["gemini-r1", "gemini-r2"]
        assert [(e.response_id, e.status) for e in events if isinstance(e, ResponseEnded)] == [
            ("gemini-r1", "completed"), ("gemini-r2", "completed"), ("gemini-r3", "cancelled")]
        assert [e.response_id for e in events if isinstance(e, ResponseIdle)][-1] == "gemini-r3"

        trace = [dict(kind=record[0], t=e.t, **record[1]) for e in events if (record := e.trace())]
        projected, uncertain = speech_projection(trace)
        assert [e["text"] for e in projected if e["kind"] == "agent_speech"] == ["On it."]
        assert uncertain  # how much of the cut turn's text was heard is not known
    asyncio.run(run())


@pytest.mark.parametrize("name,blocked,cancel", [("openai", False, False), ("grok", False, True),
                                                  ("qwen", True, False)])
def test_protocol_selects_batch_gate_and_barge_action(tmp_path, name, blocked, cancel):
    from importlib import import_module
    from unittest.mock import AsyncMock
    from duplexcua.api import Activity

    async def run():
        script = Script()
        script.info = import_module(f"duplexcua.agents.realtime.{name}").INFO
        script.interrupt, script.cancel_response = AsyncMock(), AsyncMock()
        clock = Clock()
        clock.start()
        link = LocalVoiceLink.from_profile(script, clock, MACOS_PROFILE.audio, tmp_path)
        pending = Activity(input_pending=("second",), continuation_pending=True)
        assert link.gate.should_request(pending) is not blocked
        assert not link.gate.should_request(Activity(continuation_pending=True, calls_open=1))
        await link._on_event(ResponseStarted(0, "one"))
        await link.barge("speech_started")
        script.interrupt.assert_not_awaited()
        assert script.cancel_response.await_count == int(cancel)
    asyncio.run(run())


@pytest.mark.parametrize("status,interrupted,retry", [("error", False, True), ("failed", False, True),
                                                      ("incomplete", False, True), ("incomplete", True, False),
                                                      ("cancelled", False, False)])
def test_queued_provider_failure_classification(tmp_path, status, interrupted, retry):
    from duplexcua.api import ProviderError
    from duplexcua.runner.events import LinkFailed

    async def run():
        clock = Clock()
        clock.start()
        link = LocalVoiceLink.from_profile(Script(), clock, MACOS_PROFILE.audio, tmp_path)
        events = []
        link._listener = events.append
        await link._on_event(ResponseStarted(0, "one"))
        if interrupted:
            await link.barge("speech_started")
        await link._on_event(ProviderError(0) if status == "error" else ResponseDone(0, "one", status=status))
        assert [e.error.kind for e in events if isinstance(e, LinkFailed)] == (["infra"] if retry else [])
    asyncio.run(run())


@pytest.mark.parametrize("name", ["gpt_live", "qwen_live", "seeduplex"])
def test_queued_transcript_delivery_and_playback(tmp_path, name):
    from dataclasses import replace
    from importlib import import_module
    from duplexcua.api import At, ClockAnchor, InputTranscript
    from duplexcua.runner.events import ClipEvent, InputReceived, PlaybackEnded, ResponseIdle
    from duplexcua.scoring.evidence.macos_speech import speech_projection
    from duplexcua.simulator.policies import policies_for
    from unittest.mock import Mock

    async def run():
        script = Script()
        script.info = import_module(f"duplexcua.agents.realtime.{name}").INFO
        clock = Clock()
        clock.start()
        link = LocalVoiceLink.from_profile(script, clock, MACOS_PROFILE.audio, tmp_path)
        events = []
        link._listener = events.append
        clip = replace(library(tmp_path).resolve("voice/opening.wav"), utt_id="line")
        await link.play(clip, At(0))
        _, parts = link.track.take(0, 1600, False, None)
        delivery, _ = parts[0]
        link.block_sent(parts, 0, .1, 0)
        if name == "seeduplex":
            link.receipts.sent_ms = 850
            await link._on_event(InputTranscript(0, item_id="turn", final=False))
        else:
            await link._on_event(InputTranscript(0, start_ms=0, end_ms=50, final=False, text="one"))
        link.end_clip(delivery)
        assert link.activity().input_pending == ("line",)
        if name == "seeduplex":
            link.receipts.sent_ms = 950
            await link._on_event(InputTranscript(0, item_id="turn", text="two"))
        else:
            await link._on_event(InputTranscript(0, start_ms=0, end_ms=100, final=False, text="two"))
            assert not delivery.confirmed
            if name == "qwen_live":
                await link._on_event(ClockAnchor(clock.t0, name="session_updated"))
            else:
                await link.tick(clock.raw() + 1.1)
        assert delivery.confirmed and not link.activity().input_pending
        receipt, = [e for e in events if isinstance(e, InputReceived)]
        assert receipt.extra["delivery"] == "full" and receipt.extra["utt_id"] == "line"
        if name == "gpt_live":
            assert receipt.extra["transcript"] == "onetwo"

        rid = "reply" if name == "seeduplex" else None
        if rid:
            await link._on_event(ResponseStarted(0, rid))
        await link._on_event(OutputTranscript(0, response_id=rid, start_ms=0, end_ms=50, text="word", final=False))
        await link._on_event(AudioOut(0, response_id=rid, pcm=b"\x00\x10" * link.rate))
        if rid:
            await link._on_event(ResponseDone(0, rid))
        now = clock.raw()
        await link.tick(now)
        assert link.activity().playing
        await link.tick(now + .6)
        assert link.activity().playing
        await link.tick(now + 1.2)
        end, = [e for e in events if isinstance(e, PlaybackEnded)]
        assert end.extra["transcript"] == "word" and not end.extra["interrupted"]
        assert [e.response_id for e in events if isinstance(e, ResponseIdle)] == [end.response_id]
        reminder = policies_for(MACOS_PROFILE).reminder(MACOS_PROFILE, Mock(), Mock(), script.info.policy,
                                                        busy=lambda: False)
        trace = []
        for e in events:
            reminder.on_event(e)
            if record := e.trace():
                trace.append(dict(kind=record[0], t=e.t, **record[1]))
        projected, uncertain = speech_projection(trace)
        assert not uncertain and [e["text"] for e in projected if e["kind"] == "agent_speech"] == ["word"]
        view = Mock()
        view.activity.side_effect = link.activity
        view.unheard.return_value = ()
        assert reminder.on_tick(2, .1, True, view, window_was_open=False) is None
        assert reminder.on_tick(5.8, .1, True, view, window_was_open=False) is None
        assert reminder.on_tick(6, .1, True, view, window_was_open=False).kind == "nudge"
        link._listener = reminder.on_event
        nudge = replace(clip, utt_id="nudge-normal-1")
        link._calls_open = 1
        assert not (await link.play(nudge, At(6, role="nudge"))).queued
        assert reminder.count == 0
        link._calls_open = 0
        assert (await link.play(nudge, At(7, role="nudge"))).queued
        assert reminder.count == 1
        reminder.on_event(ClipEvent(8, "nudge-ask-1", "nudge", "queued"))
        assert reminder.ask.nudged and reminder.count == 1
    asyncio.run(run())


@pytest.mark.parametrize("name,seconds,drain", [("gpt_live", 8, True), ("qwen_live", 5, False)])
def test_queued_finish_grace(name, seconds, drain):
    from importlib import import_module
    from unittest.mock import Mock
    from duplexcua.api import Activity
    from duplexcua.simulator.termination import AcceptedThenPlayed

    policy = import_module(f"duplexcua.agents.realtime.{name}").INFO.policy
    term = AcceptedThenPlayed(MACOS_PROFILE.termination, MACOS_PROFILE.ask, None, Mock(), policy)
    view = Mock()
    view.unheard.return_value = ()
    view.activity.return_value = Activity(calls_open=1)
    asyncio.run(term.on_finish(None, view, None))
    assert term.on_tick(0, True, view) is None
    view.activity.return_value = Activity(playing=True)
    assert term.on_tick(1, True, view) is None
    assert term.on_tick(seconds + .99, True, view) is None
    assert (term.on_tick(seconds + 1, True, view) is None) == drain
    if drain:
        view.activity.return_value = Activity()
        assert term.on_tick(seconds + 2, True, view).reason == "terminate"


@pytest.mark.parametrize("name", ["gpt_live", "qwen_live", "seeduplex"])
def test_early_transcript_waits_for_clip_end(tmp_path, name):
    from dataclasses import replace
    from importlib import import_module
    from duplexcua.api import At, ClockAnchor, InputTranscript
    from duplexcua.runner.events import InputReceived

    async def run():
        script = Script()
        script.info = import_module(f"duplexcua.agents.realtime.{name}").INFO
        clock = Clock()
        clock.start()
        link = LocalVoiceLink.from_profile(script, clock, MACOS_PROFILE.audio, tmp_path)
        events = []
        link._listener = events.append
        await link.play(replace(library(tmp_path).resolve("voice/opening.wav"), utt_id="line"), At(0))
        _, parts = link.track.take(0, 1600, False, None)
        delivery, _ = parts[0]
        link.block_sent(parts, 0, .1, 0)
        if name == "seeduplex":
            link.receipts.sent_ms = 850
            await link._on_event(InputTranscript(0, item_id="turn", final=False))
            link.receipts.sent_ms = 950
            await link._on_event(InputTranscript(0, item_id="turn", text="heard"))
        else:
            if name == "qwen_live":
                await link._on_event(ClockAnchor(clock.t0 - 1, name="session_updated"))
            await link._on_event(InputTranscript(0, start_ms=1000, end_ms=1100, final=False, text="heard"))
        assert not delivery.confirmed
        link.end_clip(delivery)
        assert delivery.confirmed
        await link.tick(2)
        assert len([e for e in events if isinstance(e, InputReceived)]) == 1
    asyncio.run(run())


def test_background_recording_without_speech_bounds(tmp_path):
    root = tmp_path / "audio/macos/human"
    root.mkdir(parents=True)
    data = library(root)
    manifests = tmp_path / "manifests/macos"
    manifests.mkdir(parents=True)
    (manifests / "clips.json").write_text(json.dumps({"human": {"demo": data.records}}))
    (manifests / "speech_bounds.json").write_text("{}")
    clips = ManifestClips.from_dataset(tmp_path, "human", "demo")
    ref = clips.reference("opening[0]", "other", background=True)
    piece, = clips.resolve(ref.file).pieces
    assert (piece.onset, piece.end) == (0, 1600)


@pytest.mark.parametrize("kind", ["switch", "insert"])
def test_paired_plan_validated_before_provisioning(tmp_path, kind):
    from duplexcua.api import SuiteUnavailable
    from duplexcua.envs.macos.suite import MacosRuntime

    runtime = MacosRuntime(dataset=tmp_path, deployment={}, bases={k: {"app": "demo"} for k in ("a", "b")})
    assert runtime.apps(dict(type=kind, task_id="a", expect={"to_task": "b"})) == ("demo",)
    del runtime.bases["b"]
    with pytest.raises(SuiteUnavailable, match="paired"):
        runtime.apps(dict(type=kind, task_id="a", expect={"to_task": "b"}))


def test_service_mismatch_stops_setup_and_is_not_an_attempt(tmp_path):
    from duplexcua.envs.macos.service import GuestMismatch
    from duplexcua.envs.macos.suite import MacosRuntime
    from tests.scoring.native_support import macos_card

    class Incompatible(Guest):
        async def reset(self, out_dir):
            raise GuestMismatch("catalog")

    with pytest.raises(MacosRuntime.fatal, match="catalog"):
        asyncio.run(Runner(MACOS_PROFILE).run_trial(macos_card(), session=Script(), env=Incompatible(),
                                                   library=library(tmp_path), out_dir=tmp_path))
    assert not (tmp_path / "trace.jsonl").exists()


@pytest.mark.parametrize("point", ["late", "freeze", "close", "delete"])
def test_cleanup_cannot_revoke_collected_trial(tmp_path, point, monkeypatch):
    from dataclasses import replace
    from duplexcua.api import EnvironmentFailure, SessionError
    from tests.scoring.native_support import macos_card

    if point == "late":
        from duplexcua.runner.trial import _Trial

        finish = _Trial.finish

        def late_failure(trial, reason):
            finish(trial, reason)
            trial.fail(SessionError("late failure"))

        monkeypatch.setattr(_Trial, "finish", late_failure)

    class Cleanup(Guest):
        async def close(self):
            if point == "delete":
                raise EnvironmentFailure("delete failed")

    class LateScript(Script):
        info = replace(Script.info, policy=replace(Script.info.policy, late_failure_overrides_outcome=True))

        async def close(self):
            if point == "close":
                raise SessionError("private provider text", where="close")
            return Usage()

    async def run():
        clips = library(tmp_path)
        script = LateScript()
        link = LocalVoiceLink.from_profile(script, Clock(), MACOS_PROFILE.audio, tmp_path)
        freeze = link.freeze

        async def ending():
            await freeze()
            if point == "freeze":
                raise SessionError("stop failed")

        link.freeze = ending
        # Resolve the manifest references in process as the remote engine would.
        play = link.play

        async def resolved(clip, schedule):
            return await play(replace(clip, pieces=clips.resolve(clip.file).pieces), schedule)

        link.play = resolved
        return await Runner(MACOS_PROFILE).run_trial(macos_card(), voice_link=link, env=Cleanup(),
                                                    library=clips, out_dir=tmp_path, timeout_s=2)

    result = asyncio.run(run())
    assert result.reason == "terminate" and not result.retry
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert meta["score_input"]["valid"]
    assert meta["environment_cleanup_error" if point == "delete" else "session_cleanup_error"]
    assert "private provider text" not in json.dumps(meta)
    assert json.loads((tmp_path / "final_state.json").read_text())["state"]["collect_ok"]


def test_unlimited_trial_cost_still_obeys_run_limit(tmp_path):
    from duplexcua.runner.budget import UsdBudget

    ledger = tmp_path / "ledger.jsonl"
    budget = UsdBudget(ledger, "demo", MACOS_PROFILE.budget.trial_cap_usd, 3)
    assert budget.add("one", 2) is None
    assert budget.add("two", 2).scope == "run"


def test_recheck_happens_after_pause_and_before_first_frame(tmp_path):
    track = QueueTrack()
    calls, dropped = [], []

    async def too_late():
        calls.append(True)
        return False

    track.enqueue(library(tmp_path).resolve("voice/opening.wav"), "interjection", 0, too_late)
    track.pause_until = 1
    for t in [0, 1, 2]:
        raw, parts = asyncio.run(track.next_block(lambda: t, 1600, lambda: False, dropped.append))
        assert not parts and not any(raw)
        assert len(calls) == len(dropped) == int(t >= 1)


def test_unreadable_music_stops_before_model_receives_a_sixteenth_retry(tmp_path):
    from duplexcua.envs.macos.env import MacEnvironment

    class Client(DesktopClient):
        async def request(self, method, **params):
            if method in ("audit.start", "seal"):
                return {"ok": True}
            if method == "tool.call":
                self.calls.append(params)
                return {"ok": False, "error": {"code": "UNSTABLE_OBSERVATION"}}
            return await super().request(method, **params)

    class Unstable(Script):
        async def events(self):
            await self.after_clip.wait()
            for i in range(17):
                yield ToolCallEvent(0, ToolCall(str(i), "observe", "{}", "before"))
            await asyncio.Event().wait()

        async def tool_result(self, result, observation):
            assert int(result.call_id) < 15
            return "acknowledged"

    async def run():
        clips = library(tmp_path)
        client = Client()
        card = dict(item_id="example", task_id="a", app="music", language="en", type="control",
                    opening=[{"text": "Example"}], events=[], expect={})
        bases = {"a": dict(app="music", setup=[], collect={}, initial_checks=[])}
        env = MacEnvironment(Clone(), "test", card, bases, client=client)
        script = Unstable()

        def factory(clock):
            return LocalVoiceLink.from_profile(script, clock, MACOS_PROFILE.audio, tmp_path)

        server = await VoiceLinkServer(factory, clips.resolve, token="test").listen()
        async with server:
            link = RemoteVoiceLink("127.0.0.1", server.sockets[0].getsockname()[1], clock=Clock(),
                                   token="test", info=script.info)
            result = await Runner(MACOS_PROFILE).run_trial(card, voice_link=link, env=env, library=clips,
                                                           out_dir=tmp_path, timeout_s=4)
        assert not result.retry and result.reason == "observation_unreadable", result
        assert len(client.calls) == 16
        assert validate_trace(tmp_path / "trace.jsonl") == []
        meta = json.loads((tmp_path / "meta.json").read_bytes())
        assert meta["score_input"] == {"valid": True, "failure_kind": "observation_unreadable"}

    asyncio.run(run())
