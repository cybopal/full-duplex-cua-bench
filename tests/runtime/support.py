"""Synthetic stand-ins for runtime tests: a scripted application, a scripted Realtime-format model server, a
temporary clip library, and fakes of the Web environment's collaborators. All texts are invented.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import contextlib
import wave
from types import SimpleNamespace
from pathlib import Path

import numpy as np
from aiohttp import web

from duplexcua.api import ToolSpec

SAMPLE_RATE = 16000
OUT_RATE = 24000
SPEAKER = "synthetic_voice"
NUDGE_TEXTS = ("Okay, keep going.", "好，你接着弄。")
START_URL = "http://localhost:1/start"
SNAPSHOT_HEADER = "### Snapshot"
PROBE_ERROR = "FAIL API error: scripted"


# ------------------------------------------------------------------------------------------- application
class World:
    """``steps`` maps a click target to its effect: ``{"latency": s, "url": u, "set": {...}, "error": text,
    "modal": bool}``; unknown targets do nothing. ``dom`` maps a page-condition name to a function of the
    world."""

    def __init__(self, steps=None, state=None, dom=None, checks=None):
        self.steps = steps or {}
        self.state = dict(state or {"saved": 0})
        self.dom = dom or {}
        self.checks = checks or {}
        self.url = START_URL
        self.navigations = 0
        self.n_calls = 0

    def digest(self):
        return copy.deepcopy(self.state)

    @staticmethod
    def commits(prev, cur):
        return [{"kind": f"demo.{key}_changed", "object": key, "value": cur.get(key)}
                for key in sorted(set(prev) | set(cur)) if prev.get(key) != cur.get(key)]

    def snapshot(self):
        return (f"### Page\n- Page URL: {self.url}\n- Page Title: Demo\n{SNAPSHOT_HEADER}\n```yaml\n"
                f"- button \"Step {self.n_calls}\" [ref=e{self.n_calls + 1}]\n"
                f"- text: saved {self.state.get('saved')}\n```")

    def start_text(self):
        return f"### Ran Playwright code\n```js\nawait page.goto('{self.url}');\n```\n" + self.snapshot()

    def screen(self):
        return f"{self.url}|{json.dumps(self.state, sort_keys=True)}".encode()

    async def act(self, name, args):
        """One tool call that reached the browser: ``(text, error, modal)``."""
        step = self.steps.get(args.get("target"), {})
        if step.get("latency"):
            await asyncio.sleep(step["latency"])
        self.n_calls += 1
        if step.get("error"):
            return f"### Error\n{step['error']}", True, False
        if "url" in step:
            self.url = step["url"]
            self.navigations += 1
        self.state.update(step.get("set", {}))
        head = f"### Ran Playwright code\n```js\nawait page.click('{args.get('target')}');\n```\n"
        return head + self.snapshot(), False, bool(step.get("modal"))

    def reject(self, name, arguments, names):
        """Error text for a call that never reaches the browser, else None plus the parsed arguments."""
        try:
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
        except ValueError as exc:
            return f"### Error\ninvalid JSON arguments: {exc}", None
        if name not in names:
            return f"### Error\nunknown tool {name}", args
        return None, args

    def with_snapshot(self, text):
        return text if SNAPSHOT_HEADER in text else text + "\n" + self.snapshot()

    def check(self, fn, params):
        return self.checks[fn](self, params)


TOOL_SPECS = [{"name": "browser_click", "description": "Click an element",
               "parameters": {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object",
                              "properties": {"target": {"type": "string"}}, "required": ["target"]}},
              {"name": "browser_snapshot", "description": "Read the page",
               "parameters": {"type": "object", "properties": {}}}]
STATE_CHANGING = {"browser_click"}
LOCATOR = "getByRole('button', { name: 'Save' })"  # what the fake tools report having clicked
URL_PREDICATES = {"demo.page1": lambda url: url.endswith("/page1"),
                  "demo.page2": lambda url: url.endswith("/page2")}
DOM_PREDICATES = {"demo.form_ready": {"url": URL_PREDICATES["demo.page1"], "any": [{"selector": "form"}]}}


async def read_dom(world, page, specs):
    """Fake page read with the shape of the DOM reader's result."""
    if page is None:
        return {"url": None, "gen": None, "error": "no active page",
                "rules": {name: {"value": None, "reason": "no active page", "url": None, "evidence": None}
                          for name in specs}}
    rules = {name: {"value": world.dom[name](world) if name in world.dom else None, "reason": "scripted",
                    "url": world.url, "evidence": {"el": "form"}} for name in specs}
    return {"url": world.url, "gen": f"g{world.navigations}", "error": None, "rules": rules}


# ------------------------------------------------------------------------------------------- clip library
def _voice(text, seconds=None):
    seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "big")
    rng = np.random.default_rng(seed)
    seconds = seconds or round(0.35 + 0.04 * len(text.split()) + 0.02 * (seed % 7), 2)
    lead = round(0.3 + 0.25 * seconds + 0.01 * (seed % 5), 2)
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    tone = 0.3 * np.sin(2 * np.pi * (180 + seed % 120) * t)
    quiet = 0.002 * rng.standard_normal(int(lead * SAMPLE_RATE))
    return np.concatenate([quiet, tone, quiet[: SAMPLE_RATE // 20]]).astype(np.float32)


def clip_name(text, aside=False, voice=None):
    return (hashlib.sha1(text.encode("utf-8")).hexdigest() + (".aside" if aside else "")
            + (f".bg_{voice}" if voice else "") + ".wav")


def build_library(root: Path, card: dict, human=False):
    """Write ``<root>/synthetic/<SPEAKER>/`` with a clip for every line the simulator may say."""
    folder = root / "synthetic" / SPEAKER
    folder.mkdir(parents=True, exist_ok=True)
    lines = []
    for item in card["opening"]:
        lines += [(seg["text"], False, None) for seg in (item.get("segments") or [item])]
    for ev in card.get("events", []):
        if ev["type"] == "background":
            lines.append((ev["text"], False, ev.get("voice", "radio")))
        else:
            lines.append((ev["text"], ev["type"] == "distractor", None))
    for text in [card["fallback_reply"], *(card.get("fallback_replies") or {}).values(), *NUDGE_TEXTS]:
        lines.append((text, False, None))
    rows = []
    for text, aside, voice in lines:
        samples = _voice(text)
        path = folder / clip_name(text, aside, voice)
        with wave.open(str(path), "wb") as w:
            w.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            w.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
        if human and not voice:
            rows.append({"file": path.name, "voice_onset_s": 0.2, "voice_offset_s": round(samples.size / SAMPLE_RATE - 0.05, 3)})
    if human:
        (folder / "manifest.json").write_text(json.dumps({"source": "human", "complete": True,
                                                          "user_ref_sha256": "0" * 64}))
        (folder / "manifest.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return root / "synthetic"


# ------------------------------------------------------------------------------------------- model server
class ScriptedServer:
    """Realtime-format WebSocket server; ``script(server, event)`` runs for every client frame."""

    def __init__(self, script, model="gpt-realtime-2.1"):
        self.script, self.model = script, model
        self.received, self.audio = [], []
        self.ws = self.auth = self.path = None
        self.appends = 0
        self.flags = {}

    async def handler(self, request):
        self.auth, self.path = request.headers.get("Authorization"), request.path_qs
        self.ws = web.WebSocketResponse(max_msg_size=0)
        await self.ws.prepare(request)
        await self.send({"type": "session.created", "session": {}})
        async for msg in self.ws:
            e = json.loads(msg.data)
            if e["type"] == "input_audio_buffer.append":
                self.appends += 1
                self.audio.append(hashlib.sha256(base64.b64decode(e["audio"])).hexdigest())
            else:
                self.received.append({"after_appends": self.appends, **e})
            if e["type"] == "session.update":
                await self.send({"type": "session.updated", "session": {**e["session"], "model": self.model}})
            elif e["type"] == "conversation.item.create":
                await self.send({"type": "conversation.item.added", "item": e["item"]})
            elif e["type"] == "conversation.item.truncate":
                await self.send({"type": "conversation.item.truncated", "item_id": e["item_id"],
                                 "audio_end_ms": e["audio_end_ms"]})
            await self.script(self, e)
        return self.ws

    async def send(self, e):
        await self.ws.send_str(json.dumps(e))

    def sent(self, kind):
        return [e for e in self.received if e["type"] == kind]

    def first(self, key):
        """True the first time it is called with ``key``; scripts use it for one-shot reactions."""
        if key in self.flags:
            return False
        self.flags[key] = True
        return True

    async def created(self, rid):
        await self.send({"type": "response.created", "response": {"id": rid, "status": "in_progress"}})

    async def audio_item(self, rid, item_id, seconds, transcript="Working on it.", status="completed"):
        await self.send({"type": "response.output_item.added", "response_id": rid,
                         "item": {"id": item_id, "type": "message", "role": "assistant"}})
        pcm = base64.b64encode(b"\x01\x00" * int(seconds * OUT_RATE)).decode()
        await self.send({"type": "response.output_audio.delta", "response_id": rid, "item_id": item_id, "delta": pcm})
        await self.send({"type": "response.output_audio_transcript.delta", "response_id": rid, "item_id": item_id,
                         "delta": transcript})
        await self.send({"type": "response.output_audio.done", "response_id": rid, "item_id": item_id})
        await self.send({"type": "response.output_item.done", "response_id": rid, "item": {
            "id": item_id, "type": "message", "status": status,
            "content": [{"type": "output_audio", "transcript": transcript}]}})

    async def call(self, rid, item_id, call_id, name, args):
        await self.send({"type": "response.output_item.done", "response_id": rid, "item": {
            "id": item_id, "type": "function_call", "status": "completed", "call_id": call_id, "name": name,
            "arguments": args if isinstance(args, str) else json.dumps(args)}})

    async def done(self, rid, status="completed", audio_out=10, details=None, output=()):
        await self.send({"type": "response.done", "response": {
            "id": rid, "status": status, "status_details": details, "output": [{"id": i} for i in output],
            "usage": {"input_tokens": 100, "output_tokens": audio_out,
                      "input_token_details": {"text_tokens": 100, "audio_tokens": 0, "image_tokens": 0,
                                              "cached_tokens": 0},
                      "output_token_details": {"text_tokens": 0, "audio_tokens": audio_out}}}})

    async def vad_start(self, ms, item_id):
        await self.send({"type": "input_audio_buffer.speech_started", "audio_start_ms": ms, "item_id": item_id})

    async def vad_stop(self, ms, item_id):
        await self.send({"type": "input_audio_buffer.speech_stopped", "audio_end_ms": ms, "item_id": item_id})

    def frames(self):
        """What the client sent, in a comparable form."""
        return {"path": self.path, "auth": self.auth, "events": self.received, "audio": self.audio}


async def serve(server):
    """Start the server on a loopback port; returns ``(url template, cleanup coroutine function)``."""
    app = web.Application()
    app.router.add_get("/v1/realtime", server.handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return f"ws://127.0.0.1:{port}/v1/realtime?model={{model}}", runner.cleanup


# ------------------------------------------------------------------------------------------- environment fakes
class FakePage:
    def __init__(self, world):
        self.world = world

    @property
    def url(self):
        return self.world.url


class FakeBrowser:
    def __init__(self, world):
        self.world, self.page, self.gate = world, FakePage(world), asyncio.Lock()
        self.on_dialog, self.dialog_events, self.context = None, [], None

    async def start(self):
        return self.page

    async def wait_loaded(self):
        return None

    def active_page(self):
        return self.page

    def page_key(self, page):
        return 1, self.world.navigations

    async def screenshot(self, path):
        with open(path, "wb") as fh:
            fh.write(self.world.screen())
        return path

    async def screenshot_png(self):
        return self.world.screen()

    async def settle(self):
        return None

    async def close(self):
        return None


class FakeApp:
    __name__ = "apps.demo"
    DISPLAY_NAME, ACCOUNT = "Demo", "jordan@example.test"
    POST_EPISODE_WAIT_S = 0.2
    PREDICATES, DOM_PREDICATES = URL_PREDICATES, DOM_PREDICATES

    def __init__(self, world):
        self.world = world

    async def login(self, page):
        return None

    async def start(self, page, start_url):
        return None

    def state_digest(self):
        return self.world.digest()

    def commits(self, prev, cur):
        return self.world.commits(prev, cur)


class FakeTools:
    STATE_CHANGING = frozenset(STATE_CHANGING)
    click_fallback = True

    def __init__(self, world):
        self.world, self.browser, self.on_click_fallback = world, None, None
        self.start_url, self.start_text = world.url, world.start_text()
        self.specs = tuple(ToolSpec(s["name"], s["description"], s["parameters"]) for s in TOOL_SPECS)
        self.names = {s["name"] for s in TOOL_SPECS}

    @contextlib.asynccontextmanager
    async def session(self, browser, work_dir, app):
        self.browser = browser
        yield self

    async def run_call(self, name, arguments, started, finished):
        text, args = self.world.reject(name, arguments, self.names)
        rejected = text is not None
        if not rejected:
            started(name, args)
            async with self.browser.gate:
                text, err, modal = await self.world.act(name, args)
                await finished(name, text if err else None, modal,
                               LOCATOR if name == "browser_click" and not err else None)
        return SimpleNamespace(text=self.world.with_snapshot(text), rejected=rejected, arguments=args or arguments)


def dom_reader(world):
    async def read(page, specs, timeout_s=None):
        return await read_dom(world, page, specs)

    def unknown(specs, url, reason, gen=None):
        return {"url": url, "gen": gen, "error": reason,
                "rules": {n: {"value": None, "reason": reason, "url": url, "evidence": {}} for n in specs}}
    return SimpleNamespace(read=read, unknown=unknown, visible_text_spec=lambda vt: {"any": [{"text": vt["all"]}]})
