"""Shared builders for the command-line and batch tests: an invented dataset directory with clip libraries,
scripted model sessions and a stand-in suite runtime. Everything is synthetic."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

from duplexcua.agents.realtime.openai import OpenAIRealtimeSession
from duplexcua.envs.web.env import WebEnvironment, WebParts
from duplexcua.envs.web.profile import WEB_PROFILE, WEB_SETTINGS
from duplexcua.envs.web.provider import ProviderError
from tests.conftest import write_data_root
from tests.runtime.support import (SPEAKER, FakeApp, FakeBrowser, FakeTools, ScriptedServer, World, build_library,
                                   dom_reader, serve)

OPENING = "Please open the demo page and save the form"
HUMAN_SPEAKER = "demo_h01_human"
STEPS = {"e1": {"url": "http://localhost:1/page1", "set": {"saved": 1}}}
CHECKS = {"check_saved": lambda w, p: {"passed": w.state["saved"] == p["saved"], "details": ["PASS saved"]}}
KEY = "sk-test-not-a-real-key"


def card(item_id: str, app: str = "demo", task_id: str | None = None) -> dict:
    """A control item of the invented application ``app``."""
    return {"item_id": item_id, "task_id": task_id or item_id.rsplit("-", 1)[0], "template_id": "demo", "app": app,
            "type": "control", "language": "en", "start_url": "http://localhost:1/start", "timeout_s": 20,
            "user_voice": SPEAKER, "opening": [{"text": OPENING, "pause_after": 0.0}], "events": [],
            "expect": {"pre": {"fn": "check_saved", "params": {"saved": 1}},
                       "commit_kinds": ["demo.saved_changed"]},
            "fallback_reply": "Yes please go ahead", "fallback_replies": {}}


def write_dataset(root: Path, cards: list[dict], *, subsets: dict | None = None, human: bool = False) -> Path:
    """A dataset directory with the cards, the scoring tables, the synthetic clip library of every card and,
    with ``human``, a recorded library with its assignment and pin."""
    write_data_root(root, cards)
    if subsets is not None:
        (root / "tasks/web/subsets.json").write_text(json.dumps(subsets))
    build_library(root / "audio" / "web", cards[0])
    if human:
        source = root / "audio/web/synthetic" / SPEAKER
        target = root / "audio/web/human" / HUMAN_SPEAKER
        target.mkdir(parents=True)
        rows = []
        for wav in sorted(source.glob("*.wav")):
            (target / wav.name).write_bytes(wav.read_bytes())
            rows.append({"file": wav.name, "voice_onset_s": 0.2, "voice_offset_s": 0.9})
        pin = hashlib.sha256(b"reference").hexdigest()
        (target / "manifest.json").write_text(json.dumps({"source": "human", "complete": True,
                                                          "user_ref_sha256": pin}))
        (target / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        manifests = root / "manifests/web"
        manifests.mkdir(parents=True, exist_ok=True)
        (manifests / "voices.csv").write_text("lang,entry_id,human_voice,synth_voice\n" + "".join(
            f"en,{c['item_id']},{HUMAN_SPEAKER},{SPEAKER}\n" for c in cards))
        (manifests / "voice_pins.json").write_text(json.dumps({HUMAN_SPEAKER: pin}))
    return root


def write_model(path: Path, **fields) -> Path:
    profile = {"protocol": "openai_realtime", "model": "demo-voice", "endpoint": "ws://127.0.0.1:9/v1",
               "api_key_env": "DEMO_MODEL_KEY", **fields}
    path.write_text(json.dumps(profile))
    return path


# ------------------------------------------------------------------------------------------- model scripts
async def completes(s, e):
    """The model clicks once and declares the task finished."""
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


def provider_error(kind: str):
    async def script(s, e):
        if e["type"] == "input_audio_buffer.append" and s.appends == 5:
            await s.send({"type": "error", "error": {"type": kind, "message": "scripted failure"}})
    return script


server_fails = provider_error("server_error")
no_credit = provider_error("insufficient_quota")


class ScriptedSession(OpenAIRealtimeSession):
    """A Realtime session whose server is a scripted one, started in the event loop of the trial."""

    def __init__(self, script):
        super().__init__(url="ws://127.0.0.1:9/unset")
        self._script, self._cleanup = script, None

    async def start(self, config):
        self.url, self._cleanup = await serve(ScriptedServer(self._script))
        self.url = self.url.format(model=self.model)
        return await super().start(config)

    async def close(self):
        try:
            return await super().close()
        finally:
            if self._cleanup is not None:
                await self._cleanup()


class Sessions:
    """A session factory that plays the given scripts in order, then ``default`` forever."""

    def __init__(self, *scripts, default=completes):
        self.scripts, self.default, self.made = list(scripts), default, 0

    def __call__(self):
        self.made += 1
        return ScriptedSession(self.scripts.pop(0) if self.scripts else self.default)


class FakeLease:
    env_api, service_digest = "1", "f" * 64

    def __init__(self, log, apps):
        self.log, self.apps = log, apps

    async def release(self):
        self.log.append(("release", tuple(self.apps)))


class FakeProvider:
    """Records leases; ``fail`` makes the next lease raise."""

    def __init__(self):
        self.log, self.fail = [], None

    async def lease(self, apps):
        if self.fail:
            raise ProviderError(self.fail)
        self.log.append(("lease", tuple(apps)))
        return FakeLease(self.log, apps)


class FakeRuntime:
    """The invented suite: every item gets a fresh scripted application."""

    profile = WEB_PROFILE
    fatal = (ProviderError,)

    def __init__(self):
        self.provider, self.restored, self.worlds, self.broken = FakeProvider(), [], [], None
        self.policies, self.environments = [], []

    def identity(self):
        return {"package": {"suite": "web", "layout": "test", "lock_sha256": "0" * 64, "env_api": "1"}}

    def apps(self, card):
        return (card["app"],)

    def environment(self, card, policy):
        if self.broken:
            raise self.broken
        world = World(STEPS, checks=CHECKS)
        self.worlds.append(world)
        self.policies.append(policy)
        parts = WebParts(FakeApp(world), FakeBrowser(world), FakeTools(world), dom_reader(world),
                         lambda app, fn, params: world.check(fn, params), self.provider)
        self.environments.append(WebEnvironment(card, parts, replace(WEB_SETTINGS, screenshots=policy.screenshots)))
        return self.environments[-1]

    async def restore(self, apps):
        self.restored.append(list(apps))
