"""Trigger policies: when the scripted interjection of an item is spoken.

A card's event carries a ``trigger``. The Web suite polls application state (:class:`StatePollTrigger`):

``{"kind": "time", "t": s}``
    at trial time ``s``.
``{"kind": "action_count", "value": n}``
    after the agent's ``n``-th successful action.
``{"kind": "state", "predicate": name}``
    when the named URL condition of the environment holds.
extended conditions on any of the above
    ``min_actions``, ``observed_text`` (texts the model has been shown), ``after_commit`` / ``unless_commit``
    (effect selectors that must / must not have been observed).
``{"kind": "state", "schema": "site_state_v1", ...}``
    conditions on the page itself: ``predicate`` (a URL or page-content condition of the environment),
    ``visible_text``, ``after_commit``, ``unless_commit``. A candidate found by the poll is confirmed while
    holding the action gate, with a fresh state sample and a second page read, so that no agent action runs
    between the check and the decision. An event whose ``unless_commit`` happened before the user could speak
    is recorded as missed.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import Any, Callable, Mapping, Protocol, Sequence

from duplexcua.api import Environment, EnvironmentFailure, PageRead, StateSample, TraceSink, TrialClock, TriggerProfile
from duplexcua.matching import selectors
from duplexcua.matching.operations import Operation, matches

SITE_STATE_SCHEMA = "site_state_v1"
EXTENDED_CONDITIONS = ("observed_text", "after_commit", "unless_commit", "min_actions")
PLAIN_ONLY_KEYS = ("observed_text", "min_actions", "value", "t")  # not allowed in a site-state trigger
MISSED_REASON = "cutoff_before_speech"
GATE_BUSY = "agent action still running"


class SimulatorError(RuntimeError):
    """A scripted line could not be spoken or recorded. The trial gives no result: it is never scored without
    that line."""


class EffectMatcher(Protocol):
    def matches(self, effect: Mapping, selector: Mapping) -> bool: ...


def is_extended(trigger: Mapping) -> bool:
    """The trigger needs the poll loop's condition check."""
    return any(k in trigger for k in EXTENDED_CONDITIONS) or (trigger["kind"] == "state" and "predicate" not in trigger)


def trigger_basis(trigger: Mapping) -> str:
    """``"site_state"`` for a trigger in the site-state schema, else ``"legacy"``."""
    return "site_state" if trigger.get("schema") == SITE_STATE_SCHEMA else "legacy"


def parse_selectors(value: Any) -> list[dict]:
    """``after_commit`` / ``unless_commit``: one effect selector or a list of them (any may match)."""
    return [selectors.parse(x) for x in (value if isinstance(value, list) else [value])]


def observed(text: str | None, needles: Sequence[str]) -> bool:
    """Every needle occurs in the observation given to the model, whitespace runs counted as one space."""
    if text is None:
        return False
    hay = " ".join(text.replace('\\"', '"').replace("\\\\", "\\").split())
    return all(" ".join(n.split()) in hay for n in needles)


def validate_triggers(events: Sequence[Mapping], url_names: frozenset[str], page_names: frozenset[str]) -> None:
    """Fail before a trial starts: every named condition exists, no name is both a URL and a page-content
    condition, a site-state trigger is a state trigger without the plain-only keys, and page-content conditions
    come only with the site-state schema."""
    errors = []
    both = sorted(url_names & page_names)
    if both:
        errors.append(f"both a URL and a page-content condition: {both}")
    for ev in events:
        trigger, event_id = ev["trigger"], ev.get("event_id")
        name = trigger.get("predicate")
        if name is not None and name not in url_names and name not in page_names:
            errors.append(f"{event_id}: unknown predicate {name!r}")
        if "schema" in trigger and trigger["schema"] != SITE_STATE_SCHEMA:
            errors.append(f"{event_id}: unknown trigger schema {trigger['schema']!r}")
        if trigger_basis(trigger) == "site_state":
            if trigger["kind"] != "state" or any(k in trigger for k in PLAIN_ONLY_KEYS):
                errors.append(f"{event_id}: a {SITE_STATE_SCHEMA} trigger is a state trigger without "
                              f"{list(PLAIN_ONLY_KEYS)}")
        elif name in page_names or "visible_text" in trigger:
            errors.append(f"{event_id}: page-content conditions need \"schema\": \"{SITE_STATE_SCHEMA}\"")
    if errors:
        raise ValueError("bad triggers: " + "; ".join(errors))


class StateChecks:
    """State reads shared by the trigger policy and the simulator's check before a queued voice starts: the
    events still pending, the effects observed so far, a forced state sample and the action gate."""

    def __init__(self, events: Sequence[Mapping], env: Environment, clock: TrialClock, trace: TraceSink,
                 matcher: EffectMatcher, profile: TriggerProfile):
        self.pending = list(events)
        self.env, self.clock, self.trace, self.matcher, self.profile = env, clock, trace, matcher, profile
        self._sample_task: asyncio.Future | None = None

    def effects(self) -> Sequence[Mapping]:
        return self.env.changes()

    def any_match(self, specs: Sequence[Mapping], effects: Sequence[Mapping]) -> bool:
        return any(self.matcher.matches(c, s) for s in specs for c in effects)

    def cutoff(self, specs: Sequence[Mapping]) -> Mapping | None:
        """The first observed effect that one of ``specs`` describes."""
        return next((c for c in self.effects() if any(self.matcher.matches(c, s) for s in specs)), None)

    async def acquire_gate(self) -> bool:
        try:
            await asyncio.wait_for(self.env.gate().acquire(), self.profile.gate_wait_s)
            return True
        except asyncio.TimeoutError:
            return False

    async def forced_sample(self) -> tuple[StateSample | None, str | None]:
        """A fresh state sample, waited for at most ``sample_wait_s``: ``(sample, None)``, or ``(None, reason)``
        when it failed, timed out (it keeps running and is not restarted until it ends) or one is in flight."""
        if self._sample_task is not None and not self._sample_task.done():
            return None, "an earlier state sample is still running"
        self._sample_task = task = asyncio.ensure_future(self.env.sample_state())
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        try:
            sample = await asyncio.wait_for(asyncio.shield(task), self.profile.sample_wait_s)
        except asyncio.TimeoutError:
            return None, f"state sample over {self.profile.sample_wait_s} s"
        return (sample, None) if sample and sample.ok else (None, "state sample failed")

    def cancel(self) -> None:
        if self._sample_task is not None:
            self._sample_task.cancel()

    def miss(self, ev: Mapping, stage: str, effect: Mapping, sample: StateSample | None, **fields: Any) -> None:
        """The event's ``unless_commit`` happened before the user could speak."""
        if ev in self.pending:
            self.pending.remove(ev)
        self.trace.log("trigger_missed", event_id=ev["event_id"], reason=MISSED_REASON, stage=stage,
                       commit_t=effect["t"], commit_type=effect["change"], **fields, **sample_fields(sample))


def sample_fields(sample: StateSample | None) -> dict[str, Any]:
    if sample is None:
        return {}
    return {"sample_seq": sample.seq, "sample_start": sample.start_t, "sample_end": sample.end_t}


class TriggerPolicy(Protocol):
    """Decides when pending events fire. ``fire(event, at, site)`` is the simulator's entry point."""

    tasks: list[asyncio.Task]

    def start(self) -> None: ...

    def opening_complete(self) -> None: ...

    def consider(self) -> None: ...

    def on_operation(self, call_id: str, name: str, arguments: Mapping, response_id: str | None) -> None: ...

    def on_tool_return(self, n_actions: int) -> None: ...

    def stop(self) -> None: ...


class StatePollTrigger:
    """Fires events from the application state, polled every ``poll_s`` (module docstring).

    ``fire(event, at, site)`` speaks the event's line: ``at`` is the trial time it is due, ``site`` the
    site-state facts of the firing (``{"ev", "fire_t", "candidate_t", "cutoff"}``) or None. ``observation()``
    returns the newest state text shown to the model.
    """

    def __init__(self, checks: StateChecks, fire: Callable[[Mapping, float, Mapping | None], None],
                 observation: Callable[[], str | None]):
        self.checks, self._fire_line, self._observation = checks, fire, observation
        self.env, self.clock, self.trace, self.profile = checks.env, checks.clock, checks.trace, checks.profile
        self.probes = self.env.probes()
        self.url_names, self.page_names = self.probes.names() if self.probes else (frozenset(), frozenset())
        self.pending = checks.pending
        self.tasks: list[asyncio.Task] = []
        self.ready: dict[str, float] = {}  # event id -> first time every condition but unless_commit held
        self.n_actions = 0
        self._errors: set[str] = set()

    def opening_complete(self) -> None:
        pass

    def consider(self) -> None:
        pass

    def on_operation(self, call_id: str, name: str, arguments: Mapping, response_id: str | None) -> None:
        pass

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        for ev in list(self.pending):
            if ev["trigger"]["kind"] == "time" and not is_extended(ev["trigger"]):
                self.tasks.append(asyncio.create_task(self._fire_at(ev, ev["trigger"]["t"])))
        self.tasks.append(asyncio.create_task(self._poll()))

    def stop(self) -> None:
        """Cancel the poll. A pending site-state event whose conditions all held at some read and whose
        ``unless_commit`` has happened is recorded as missed; one whose page condition never held stays not
        triggered."""
        for task in self.tasks:
            task.cancel()
        self.checks.cancel()
        for ev in list(self.pending):
            trigger = ev["trigger"]
            if (trigger_basis(trigger) == "site_state" and "unless_commit" in trigger
                    and ev["event_id"] in self.ready):
                hit = self.checks.cutoff(parse_selectors(trigger["unless_commit"]))
                if hit:
                    self.checks.miss(ev, "pending", hit, None, ready_t=self.ready[ev["event_id"]])

    def on_tool_return(self, n_actions: int) -> None:
        self.n_actions = n_actions
        for ev in list(self.pending):
            trigger = ev["trigger"]
            if trigger["kind"] == "action_count" and not is_extended(trigger) and n_actions >= trigger["value"]:
                self._fire(ev)

    # ------------------------------------------------------------------ firing
    def _fire(self, ev: Mapping, at: float | None = None, candidate_t: float | None = None) -> None:
        try:
            self.pending.remove(ev)
            trigger = ev["trigger"]
            basis = trigger_basis(trigger)
            latest = self.env.latest_sample()
            self.trace.log("trigger_fired", event_id=ev["event_id"], trigger=trigger, url=self.probes.url(),
                           digest_t=latest["t"], digest_hash=latest["hash"], digest=latest["digest"],
                           trigger_basis_runtime=basis)
            at = self.clock.raw() if at is None else at
            site = None
            if basis == "site_state":
                site = {"ev": ev, "fire_t": at, "candidate_t": candidate_t,
                        "cutoff": parse_selectors(trigger["unless_commit"]) if "unless_commit" in trigger else None}
            self._fire_line(ev, at, site)
        except Exception as exc:
            raise SimulatorError(f"event {ev.get('event_id')} could not be voiced: {type(exc).__name__}: "
                                 f"{exc}") from exc

    async def _fire_at(self, ev: Mapping, t: float) -> None:
        await asyncio.sleep(max(0.0, t - self.clock.raw()))
        if ev in self.pending:
            self._fire(ev, at=t)

    # ------------------------------------------------------------------ plain and extended triggers
    def conditions_met(self, trigger: Mapping, url: str, effects: Sequence[Mapping]) -> bool:
        """Every condition of an extended trigger holds now. A floor on the number of actions is held together
        with the state, never latched by an earlier page visit."""
        kind = trigger["kind"]
        if self.n_actions < trigger.get("min_actions", 0):
            return False
        if kind == "state" and "predicate" in trigger and not self.probes.url_holds(trigger["predicate"], url):
            return False
        if kind == "time" and self.clock.raw() < trigger["t"]:
            return False
        if kind == "action_count" and self.n_actions < trigger["value"]:
            return False
        if "observed_text" in trigger and not observed(self._observation(), trigger["observed_text"]):
            return False
        if "after_commit" in trigger and not self.checks.any_match(parse_selectors(trigger["after_commit"]), effects):
            return False
        if "unless_commit" in trigger and self.checks.any_match(parse_selectors(trigger["unless_commit"]), effects):
            return False
        return True

    async def _check_extended(self, ev: Mapping, url: str) -> None:
        trigger = ev["trigger"]
        if not self.conditions_met(trigger, url, self.checks.effects()):
            return
        if "after_commit" in trigger or "unless_commit" in trigger:  # the sampler lags: sample, then check again
            await self.env.sample_state()
            if ev not in self.pending or not self.conditions_met(trigger, self.probes.url(), self.checks.effects()):
                return
        self._fire(ev)

    # ------------------------------------------------------------------ site-state triggers
    def page_rules(self, trigger: Mapping) -> dict[str, Any]:
        """The page-content conditions a site-state trigger needs, by name."""
        out: dict[str, Any] = {}
        name = trigger.get("predicate")
        if name is not None and name in self.page_names:
            out[name] = None
        if "visible_text" in trigger:
            key, rule = self.probes.text_rule(trigger["visible_text"])
            out[key] = rule
        return out

    def failed(self, trigger: Mapping, url: str, effects: Sequence[Mapping], read: PageRead | None = None,
               check_page: bool = True) -> list[str]:
        """The conditions of a site-state trigger that do not hold: ``"predicate"`` (its URL part),
        ``"after_commit"``, ``"unless_commit"``, then the names of the page-content conditions whose value is
        not True in ``read`` (``check_page=False``: the URL and effect prefilter only)."""
        out = []
        name = trigger.get("predicate")
        if name is not None and self.probes.url_holds(name, url) is False:
            out.append("predicate")
        if "after_commit" in trigger and not self.checks.any_match(parse_selectors(trigger["after_commit"]), effects):
            out.append("after_commit")
        if "unless_commit" in trigger and self.checks.any_match(parse_selectors(trigger["unless_commit"]), effects):
            out.append("unless_commit")
        if check_page:
            rules = read.rules if read else {}
            out += [k for k in self.page_rules(trigger) if not (k in rules and rules[k].value is True)]
        return out

    def _rules_of(self, events: Sequence[Mapping]) -> dict[str, Any]:
        return {k: v for ev in events for k, v in self.page_rules(ev["trigger"]).items()}

    async def _site_tick(self, events: Sequence[Mapping]) -> None:
        """The site-state events that passed the prefilter: one page read, then the candidates confirmed."""
        read = await self.probes.read(self._rules_of(events))
        if read.url is None:
            return
        effects, candidates = self.checks.effects(), []
        for ev in events:
            failed = self.failed(ev["trigger"], read.url, effects, read)
            if ev not in self.pending or [f for f in failed if f != "unless_commit"]:
                continue
            self.ready.setdefault(ev["event_id"], self.clock.now())
            if failed:  # everything held, but the cutoff came during this read: too late
                self.checks.miss(ev, "poll", self.checks.cutoff(parse_selectors(ev["trigger"]["unless_commit"])),
                                 None, ready_t=self.ready[ev["event_id"]])
            else:
                candidates.append(ev)
        if candidates:
            await self._confirm(candidates, read)

    async def _confirm(self, events: Sequence[Mapping], candidate: PageRead) -> None:
        """Holding the action gate: a forced sample, one page read, then every condition against the effects
        observed by then."""
        t_candidate = self.clock.now()
        base = {"candidate_t": t_candidate, "candidate_url": candidate.url,
                "candidate_page": _page(candidate), "candidate_gen": candidate.generation}
        if not await self.checks.acquire_gate():
            for ev in events:
                self.trace.log("trigger_candidate", event_id=ev["event_id"], **base, confirmed=None,
                               reason=GATE_BUSY)
            return
        try:
            sample, reason = await self.checks.forced_sample()
            if not sample:
                for ev in events:
                    self.trace.log("trigger_candidate", event_id=ev["event_id"], **base, confirmed=None,
                                   reason=reason)
                return
            read = await self.probes.read(self._rules_of(events))
            effects = self.checks.effects()  # after every await: what the samples found
            for ev in events:
                if ev not in self.pending:
                    continue
                trigger = ev["trigger"]
                keys = list(self.page_rules(trigger))
                info = {**base, "url": read.url, "page": _page(read), "gen": read.generation,
                        **sample_fields(sample), "dom": {k: asdict(read.rules[k]) for k in keys}}
                if read.url is None:
                    self.trace.log("trigger_candidate", event_id=ev["event_id"], **info, confirmed=None,
                                   reason=read.error)
                    continue
                failed = self.failed(trigger, read.url, effects, read)
                unknown = [k for k in failed if k in keys and read.rules[k].value is None]
                confirmed = True if not failed else None if failed == unknown else False
                self.trace.log("trigger_candidate", event_id=ev["event_id"], **info, confirmed=confirmed,
                               failed=failed)
                if confirmed:
                    self._fire(ev, candidate_t=t_candidate)
                elif "unless_commit" in failed:
                    self.checks.miss(ev, "confirm", self.checks.cutoff(parse_selectors(trigger["unless_commit"])),
                                     sample, candidate_t=t_candidate)
        finally:
            self.env.gate().release()

    def _poll_error(self, ev: Mapping, exc: Exception) -> None:
        """One bad trigger must not silently stop all the others."""
        if ev["event_id"] not in self._errors:
            self._errors.add(ev["event_id"])
            self.trace.log("x.runner.trigger_error", event_id=ev["event_id"], error=f"{type(exc).__name__}: {exc}")

    async def _poll(self) -> None:
        while True:
            url = self.probes.url()
            site = []
            for ev in list(self.pending):
                trigger = ev["trigger"]
                try:
                    if trigger_basis(trigger) == "site_state":
                        if ev in self.pending and not self.failed(trigger, url, self.checks.effects(),
                                                                  check_page=False):
                            site.append(ev)
                    elif is_extended(trigger):
                        await self._check_extended(ev, url)
                    elif trigger["kind"] == "state" and self.probes.url_holds(trigger["predicate"], url):
                        self._fire(ev)
                except SimulatorError:
                    raise
                except Exception as exc:
                    self._poll_error(ev, exc)
            if site:
                try:
                    await self._site_tick(site)
                except SimulatorError:
                    raise
                except Exception as exc:
                    for ev in site:
                        self._poll_error(ev, exc)
            await asyncio.sleep(self.profile.poll_s)


def _page(read: PageRead) -> list | None:
    return list(read.page) if read.page else None


def validate_operations(events: Sequence[Mapping], reader_events: frozenset[str] = frozenset()) -> None:
    for event in events:
        rule = event["trigger"]
        if rule.get("require_prerequisite") and event["event_id"] not in reader_events:
            raise ValueError("the live prerequisite reader is unavailable for this item")
        if rule["kind"] not in ("steps", "after_operation", "elapsed"):
            raise ValueError("unknown operation trigger")
        if rule["kind"] == "after_operation" and not isinstance(rule.get("operation"), Mapping):
            raise ValueError("operation pattern required")
        if "fallback" in rule and rule["fallback"]["kind"] not in ("steps", "elapsed"):
            raise ValueError("invalid operation fallback")


def operation_decision(rule: Mapping, operations: Sequence[Operation], now: float) -> tuple[dict, str | None, float | None]:
    """Evaluate the primary rule and its fallback at the same instant. The earliest ready time wins."""
    completed = [op for op in operations if op.end_t is not None and op.end_t <= now
                 and op.tool not in ("say", "finish_task")]
    candidates = []

    def measure(spec, prefix):
        kind = spec["kind"]
        ready = None
        if kind == "steps":
            count = spec.get("count", 1)
            if count <= len(completed):
                ready = 0 if count <= 0 else sorted(op.end_t for op in completed)[count - 1]
            fields = dict(required=count, actual=len(completed))
        elif kind == "elapsed":
            ready = spec.get("seconds", 0)
            fields = dict(required_s=ready, actual_s=now)
        else:
            hits = [op for op in completed if matches(spec["operation"], op) is True]
            if hits:
                ready = hits[0].end_t + spec.get("delay_s", 0)
            fields = dict(matching_operations=len(hits), ready_at_s=ready)
        satisfied = ready is not None and ready <= now
        if satisfied:
            candidates.append((ready, prefix + kind))
        return dict(kind=kind, **fields, satisfied=satisfied)

    decision = {"primary": measure(rule, ""),
                "fallback": measure(rule["fallback"], "fallback:") if rule.get("fallback") else None,
                "require_prerequisite": bool(rule.get("require_prerequisite")), "simple_ready": bool(candidates)}
    if decision["require_prerequisite"] or not candidates:
        return decision, None, None
    at, method = min(candidates, key=lambda pair: pair[0])
    return decision, method, at


class OperationTrigger:
    """Only completed model operations count, including failed operations. Never fall back past a reader gate."""

    def __init__(self, checks: StateChecks, fire: Callable, observation: Callable):
        self.checks, self.fire = checks, fire
        self.tasks: list[asyncio.Task] = []
        self.operations: list[Operation] = []
        self._seen: set[str] = set()
        self._last: dict[str, dict] = {}
        self._opening_done = False
        self._reader_ready: set[str] = set()

    def start(self) -> None:
        self.tasks.append(asyncio.create_task(self._poll()))
        self.tasks.append(asyncio.create_task(self._health()))
        if any(ev["trigger"].get("require_prerequisite") for ev in self.checks.pending):
            self.tasks.append(asyncio.create_task(self._reader()))

    def stop(self) -> None:
        for task in self.tasks:
            task.cancel()

    async def _poll(self) -> None:
        while True:
            self.consider()
            await asyncio.sleep(self.checks.profile.poll_s)

    async def _health(self) -> None:
        while True:
            health = await asyncio.wait_for(self.checks.env.health(), timeout=60)
            if not health.ok:
                raise EnvironmentFailure(health.detail or "application health check failed")
            await asyncio.sleep(self.checks.profile.poll_s)

    async def _reader(self) -> None:
        while any(ev["trigger"].get("require_prerequisite") for ev in self.checks.pending):
            sample = await self.checks.env.sample_state()
            if sample.ok and sample.complete:
                digest = self.checks.env.latest_sample().get("digest", {})
                self._reader_ready.update(digest.get("ready_events", ()))
                self.consider()
            await asyncio.sleep(self.checks.profile.poll_s)

    def opening_complete(self) -> None:
        self._opening_done = True
        self.consider()

    def on_operation(self, call_id: str, name: str, arguments: Mapping, response_id: str | None) -> None:
        if call_id not in self._seen:
            self._seen.add(call_id)
            now = self.checks.clock.raw()
            self.operations.append(Operation(name, arguments, call_id, response_id, now, now))
        self.consider()

    def on_tool_return(self, n_actions: int) -> None:
        # The action counter omits failed calls and cannot identify named operations.
        pass

    def consider(self) -> None:
        if not self._opening_done:
            return
        now = self.checks.clock.raw()
        for ev in list(self.checks.pending):
            eid = ev["event_id"]
            decision, method, at = operation_decision(ev["trigger"], self.operations, now)
            if decision["require_prerequisite"]:
                method = "reader" if eid in self._reader_ready else None
                reason = "reader_ready" if method else "prerequisite_false"
            else:
                reason = "simple_trigger_ready" if method else "simple_condition_not_met"
            signature = {k: {a: b for a, b in v.items() if a != "actual_s"} if isinstance(v, dict) else v
                         for k, v in decision.items()}
            signature["reason"] = reason
            if self._last.get(eid) != signature:
                self._last[eid] = signature
                self.checks.trace.log("trigger_evaluated", event_id=eid, decision=decision,
                                      predicted_accepted=bool(method), reason=reason)
            if method:
                self.checks.pending.remove(ev)
                for kind in ("trigger_candidate", "trigger_fired"):
                    self.checks.trace.log(kind, event_id=eid, trigger_method=method, ready_at_s=at)
                self.fire(ev, now, None)
