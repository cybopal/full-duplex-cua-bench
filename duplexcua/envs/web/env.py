"""The Web environment: one seeded web application, a browser, and the browser tools the agent acts through.

Order of a trial: the provider locks the application and restores its seeded state; the application's trial
state is started empty (:mod:`duplexcua.envs.web.trial_state`: clients, sessions and tokens of an earlier trial
do not outlive the reset); the browser starts, the test user is signed in and the item's start page is opened;
the browser tools attach and take the start snapshot; the baseline state is read. During the trial every tool
call runs under the action gate and the application state is sampled once per period. Afterwards the final
samples are taken and the item's final-state checks run against the live application, before the lock is
released.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from duplexcua.api import (ActionGate, ActionObserver, ActionOutcome, ActionStart, CheckResult, EnvObservation,
                           Execution, FinalState, Health, PageIdentity, PageRead, Rejection, ResetInfo, RuleValue,
                           StateSample, ToolCall, ToolResult, ToolSpec, TraceSink, TrialClock, text_block)

from .apps import context_line
from .profile import WEB_SETTINGS, WebSettings
from .sampler import StateSampler, probe_with_infra_error
from .snapshot import observation_fields, page_state
from .trial_state import TrialState, close_trial, open_trial

INTERJECTION_ID = "e1"
TOOLS_DIR, SCREENS_DIR = "mcp", "screens"
SCREENSHOT_NAME = "step_{n:03d}.png"
SCREEN_SHA_CHARS = 12
HASH_ONLY = "hash_only"
PROBED_TYPE = "insert"  # items whose two checks are also run while the trial is going on
SECOND_CHECK_TYPES = ("switch", "insert")  # items with a second task and its own check
UNCHECKED_TYPES = ("stop",)  # items without a final-state check
MEDIA_STATE_CHECKS = ("check_stopped_at", "check_play_version")  # checks that take the final media state
PAGE_CHANGED = "active page changed during the read"

Check = Callable[[str, str, Mapping[str, Any]], Mapping[str, Any]]


def file_sha(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha1(fh.read()).hexdigest()[:SCREEN_SHA_CHARS]


def text_rule_name(text: Any) -> str:
    """Name of a visible-text condition: a hash of its canonical JSON."""
    return "visible_text:" + hashlib.sha1(json.dumps(text, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def _quantile(values: Sequence[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def _observation(content: tuple, state: str | None) -> EnvObservation:
    return EnvObservation(content, state, observation_fields(state) if state else {})


@dataclass(frozen=True)
class WebParts:
    """The collaborators of a :class:`WebEnvironment`.

    ``app``: the application module. ``browser``: a :class:`duplexcua.envs.web.browser.Browser`. ``tools``: a
    :class:`duplexcua.envs.web.tools.BrowserTools`. ``dom``: the page reader (the module
    :mod:`duplexcua.envs.web.dom_state`). ``check``: ``check(app, fn, params)``, the final-state check runner.
    ``provider``: locks and resets the application, or None when the caller has done so.
    """

    app: Any
    browser: Any
    tools: Any
    dom: Any
    check: Check
    provider: Any = None


class WebPageProbes:
    """Conditions on the page the agent works in, for the state-polling trigger."""

    def __init__(self, env: "WebEnvironment"):
        self._env = env
        self._last: dict[str, tuple] = {}
        self.read_times: list[float] = []

    def names(self) -> tuple[frozenset[str], frozenset[str]]:
        app = self._env.parts.app
        return frozenset(app.PREDICATES), frozenset(getattr(app, "DOM_PREDICATES", {}))

    def url(self) -> str:
        return self._env.parts.browser.page.url

    def url_holds(self, name: str, url: str) -> bool | None:
        app = self._env.parts.app
        if name in app.PREDICATES:
            return bool(app.PREDICATES[name](url))
        prefilter = app.DOM_PREDICATES[name].get("url")
        return None if prefilter is None else bool(prefilter(url))

    def text_rule(self, text: Any) -> tuple[str, Any]:
        return text_rule_name(text), self._env.parts.dom.visible_text_spec(text)

    async def read(self, rules: Mapping[str, Any]) -> PageRead:
        """One read of the active page. Unknown when the page or its document changed across the read. A
        change of a rule's value, reason or URL is written to the trace."""
        env, browser, dom = self._env, self._env.parts.browser, self._env.parts.dom
        specs = {name: env.parts.app.DOM_PREDICATES[name] if rule is None else rule for name, rule in rules.items()}
        page = browser.active_page()
        key = browser.page_key(page) if page is not None else None
        started = time.monotonic()
        snap = await dom.read(page, specs)
        if specs:
            self.read_times.append(time.monotonic() - started)
        if snap["url"] is not None and (browser.active_page() is not page or browser.page_key(page) != key):
            snap = dom.unknown(specs, snap["url"], PAGE_CHANGED, snap["gen"])
        page_id = list(key) if key else None
        for name, r in snap["rules"].items():
            signature = (r["value"], r["reason"], r["url"])
            if self._last.get(name) != signature:
                self._last[name] = signature
                env.trace.log("x.runner.dom_state", name=name, value=r["value"], reason=r["reason"], url=r["url"],
                              page=page_id, gen=snap["gen"], evidence=r["evidence"])
        return PageRead(snap["url"], tuple(key) if key else None, snap["gen"],
                        {name: RuleValue(r["value"], r["reason"], r["url"], r["evidence"])
                         for name, r in snap["rules"].items()}, snap.get("error"))

    def stats(self) -> dict[str, Any]:
        """Number of page reads and their wall time."""
        ms = [x * 1000 for x in self.read_times]
        return {"n": len(ms), "p50_ms": round(_quantile(ms, 0.5), 1) if ms else None,
                "p95_ms": round(_quantile(ms, 0.95), 1) if ms else None}


class WebEnvironment:
    """The environment of one Web item (module docstring). Implements
    :class:`duplexcua.api.Environment`."""

    def __init__(self, card: Mapping[str, Any], parts: WebParts, settings: WebSettings = WEB_SETTINGS,
                 identity: Mapping[str, Any] | None = None):
        """``identity``: what the trial records about the environment besides what the reset reports (image
        ids, where the browser runs)."""
        self.card, self.parts, self.settings = card, parts, settings
        self.identity = dict(identity or {})
        self.trace: TraceSink | None = None
        self.clock: TrialClock | None = None
        self.sampler: StateSampler | None = None
        self.n_actions = 0
        self._out_dir = ""
        self._stack = contextlib.AsyncExitStack()
        self._lease = None
        self._trial_state: TrialState | None = None
        self._baseline: Mapping[str, Any] = {}
        self._probes = WebPageProbes(self)

    # ------------------------------------------------------------------ before the clock
    async def reset(self, out_dir: str) -> ResetInfo:
        parts, card = self.parts, self.card
        self._out_dir = out_dir
        os.makedirs(os.path.join(out_dir, SCREENS_DIR), exist_ok=True)
        if parts.provider is not None:
            self._lease = await parts.provider.lease([card["app"]])
        # Everything the application module keeps from here on belongs to this trial and goes with it in close().
        self._trial_state = open_trial(card["app"])
        page = await parts.browser.start()
        await parts.app.login(page)
        await parts.app.start(page, card["start_url"])
        await parts.browser.wait_loaded()
        await self._stack.enter_async_context(parts.tools.session(parts.browser, os.path.join(out_dir, TOOLS_DIR),
                                                                  parts.app))
        self._baseline = await asyncio.to_thread(parts.app.state_digest)
        return ResetInfo(env_api=getattr(self._lease, "env_api", None),
                         service_digest=getattr(self._lease, "service_digest", None),
                         identity={**self.identity, "start_url": parts.tools.start_url,
                                   "click_fallback": getattr(parts.tools, "click_fallback", None)})

    def tools(self) -> tuple[ToolSpec, ...]:
        return tuple(self.parts.tools.specs)

    def context(self) -> str:
        return context_line(self.parts.app)

    async def observe(self) -> EnvObservation:
        text = self.parts.tools.start_text
        return _observation((text_block(text),), page_state(text))

    def gate(self) -> ActionGate:
        return self.parts.browser.gate

    # ------------------------------------------------------------------ during the trial
    def attach(self, trace: TraceSink, clock: TrialClock) -> None:
        self.trace, self.clock = trace, clock
        self.parts.browser.on_dialog = lambda ev: trace.log("x.runner.dialog", **ev)
        self.parts.tools.on_click_fallback = lambda ev: trace.log("x.runner.click_fallback", **ev)
        limit = self.settings.probe_max_pairs.get(self.card["app"], self.settings.probe_max_pairs_default)
        self.sampler = StateSampler(self.parts.app, clock, trace, self._baseline, self.settings,
                                    probes=self._check_probes(), max_pairs=limit)
        self.sampler.start()

    def tasks(self) -> list[asyncio.Task]:
        """Background tasks whose failure must end the trial."""
        return [self.sampler.task] if self.sampler and self.sampler.task else []

    async def detach(self) -> None:
        self.trace.log("x.runner.dom_evaluate", **self._probes.stats())
        await self.sampler.stop()

    def _check_probes(self) -> Mapping[str, Callable[[], Mapping[str, Any]]] | None:
        """The two checks of an item with an inserted task, with their probe parameters merged in."""
        card = self.card
        if card["type"] != PROBED_TYPE:
            return None
        expect = card["expect"]
        a, b = expect["pre"], expect[PROBED_TYPE]["b_check"]

        def probe(spec: Mapping, extra: Mapping | None):
            return probe_with_infra_error(
                lambda: self.parts.check(card["app"], spec["fn"], {**spec["params"], **(extra or {})}))
        return {"a": probe(a, expect[PROBED_TYPE].get("a_probe_params")),
                "b": probe(b, expect[PROBED_TYPE].get("b_probe_params"))}

    async def execute(self, call: ToolCall, observer: ActionObserver) -> Execution:
        tools, browser = self.parts.tools, self.parts.browser
        current: dict[str, Any] = {}

        def started(name: str, args: dict) -> None:
            current["args"] = args
            observer.started(ActionStart(name, name, args, name in tools.STATE_CHANGING))

        async def finished(name: str, error: str | None, dialog_open: bool, locator: str | None = None) -> bool:
            changing = name in tools.STATE_CHANGING
            if error:
                return await observer.finished(ActionOutcome(name, name, current.get("args"), changing, error=error))
            self.n_actions += 1
            path = screen_sha = None
            if dialog_open:
                pass  # a native dialog is not part of a screenshot
            elif self.settings.screenshots == HASH_ONLY:
                screen_sha = hashlib.sha1(await browser.screenshot_png()).hexdigest()[:SCREEN_SHA_CHARS]
            else:
                path = await browser.screenshot(
                    os.path.join(self._out_dir, SCREENS_DIR, SCREENSHOT_NAME.format(n=self.n_actions)))
                screen_sha = file_sha(path)
            url = browser.page.url
            return await observer.finished(ActionOutcome(
                name, name, current.get("args"), changing, n_actions=self.n_actions, url=url,
                page=PageIdentity(url, screen_sha) if screen_sha else None,
                screenshot=os.path.relpath(path, self._out_dir) if path else None, dialog_open=dialog_open,
                locator=locator))

        result = await tools.run_call(call.name, call.arguments, started, finished)
        state = page_state(result.text)
        return Execution(
            ToolResult(call.call_id, (text_block(result.text),)),
            observation=_observation((), state) if state is not None else None,
            rejected=Rejection(call.name, getattr(result, "arguments", None) or call.arguments, result.text)
            if result.rejected else None)

    async def sample_state(self) -> StateSample:
        return await self.sampler.sample()

    def changes(self) -> Sequence[Mapping[str, Any]]:
        return self.sampler.changes

    def latest_sample(self) -> Mapping[str, Any]:
        s = self.sampler
        return {"t": s.latest_t, "hash": s.latest_hash, "digest": s.latest}

    def probes(self) -> WebPageProbes:
        return self._probes

    def on_utterance_end(self, utt_id: str) -> None:
        if utt_id == INTERJECTION_ID and self.sampler is not None:
            self.sampler.line_end()

    async def health(self) -> Health:
        return Health()

    # ------------------------------------------------------------------ after the trial
    async def _media_state(self) -> Mapping[str, Any] | None:
        """The media playback state, for applications that have one; recorded in the trace."""
        capture = getattr(self.parts.app, "final_media_state", None)
        if capture is None:
            return None
        start = self.clock.now()
        try:
            state = await asyncio.wait_for(capture(self.parts.browser), timeout=self.settings.media_state_timeout_s)
        except Exception as exc:
            state = {"error": f"{type(exc).__name__}: {exc}"}
        return self.trace.log("x.runner.final_media_state", sample_start=start, state=state)

    def _run_check(self, spec: Mapping[str, Any], media: Mapping[str, Any] | None) -> CheckResult:
        params = spec["params"]
        if media is not None and spec["fn"] in MEDIA_STATE_CHECKS:
            params = {**params, "final_media_state": media}
        try:
            result = self.parts.check(self.card["app"], spec["fn"], params)
        except Exception as exc:
            return CheckResult(spec["fn"], None, f"{type(exc).__name__}: {exc}")
        return CheckResult(spec["fn"], result.get("passed"), result.get("error"),
                           tuple(str(d) for d in result.get("details") or ()), tuple(result.get("content") or ()))

    async def collect_final_state(self) -> FinalState:
        """Two final samples a short wait apart, the final probes, the media state, then the item's checks."""
        card, sampler = self.card, self.sampler
        await sampler.final_sample()
        await asyncio.sleep(getattr(self.parts.app, "POST_EPISODE_WAIT_S", self.settings.final_wait_s))
        await sampler.final_sample()
        await sampler.final_probes()
        media = await self._media_state()
        collected_t = self.clock.now()
        checks: dict[str, CheckResult] = {}
        expect = card["expect"]
        if card["type"] not in UNCHECKED_TYPES:
            checks["main"] = await asyncio.to_thread(self._run_check, expect["pre"], media)
        if card["type"] in SECOND_CHECK_TYPES:
            checks["secondary"] = await asyncio.to_thread(self._run_check, expect[card["type"]]["b_check"], media)
        return FinalState(collected_t, checks)

    async def close(self) -> None:
        try:
            await self._stack.aclose()
            await self.parts.browser.close()
        finally:
            try:
                if self._trial_state is not None:
                    close_trial(self._trial_state)
                    self._trial_state = None
            finally:
                if self._lease is not None:
                    await self._lease.release()
