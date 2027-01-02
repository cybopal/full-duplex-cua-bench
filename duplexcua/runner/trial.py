"""One trial: one item, one agent session, one environment.

:meth:`Runner.run_trial` resets the environment, starts the session, starts the trial clock and then runs until
a policy ends the trial or its deadline passes. It writes the trial directory::

    trace.jsonl            the event timeline
    final_state.json       final-state checks and state
    meta.json              provenance and the session record
    observations/NNNN.txt  model-visible observations referenced from the trace

The runner holds no protocol logic (that is the session's), no audio logic (the link's) and no numbers (the
platform profile's). It executes tool calls one at a time, feeds the policies and writes the trace.
"""
from __future__ import annotations

import asyncio
import collections
import datetime
import hashlib
import json
import os
import traceback
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping

from duplexcua.agents.prompts import FINISH_TOOL_NAME, PromptSet, load_prompts
from duplexcua.api import (ClockSync, CAP_INPUT_RECEIPTS, CAP_PLAYBACK, ActionOutcome, ActionStart, AgentSession, EnvObservation,
                           Environment, EnvironmentFailure, FinalState, Observation, PlatformProfile, ResetInfo,
                           SessionConfig, SessionError, SessionRecord, SetupInvalid, ToolResult, TrialEvidence,
                           TraceHeader, TrialPolicy, Usage, text_block)
from duplexcua.audio.clips import ClipLibrary
from duplexcua.matching import text_tiers
from duplexcua.matching.selectors import EffectMatcher
from duplexcua.simulator.policies import policies_for
from duplexcua.simulator.simulator import UserSimulator
from duplexcua.simulator.termination import Declared, End, Reply
from duplexcua.simulator.triggers import SimulatorError, StateChecks, TriggerPolicy
from duplexcua.simulator.view import Delivery

from .recording import recording_policy
from .budget import ConnectionBudget, UsdBudget
from .events import (Activity, AgentSpeech, AudioDelivered, ClipEvent, Diagnostic, InputReceived, InputTranscribed, LinkEvent,
                     LinkFailed, ProviderErrorSeen, ResponseBegan, ResponseEnded, ToolCallIssued, ToolCallWithdrawn)
from .link import LocalVoiceLink, VoiceLink
from .tracelog import Clock, TraceLog

COMPLETED, INVALID, QUOTA_EXHAUSTED = "completed", "invalid", "quota_exhausted"
# Why a trial gave no result (TrialResult.kind).
INFRA, RATE_LIMITED, PROTOCOL, CLIENT_ERROR, QUOTA, BUDGET = ("infra", "rate_limited", "protocol", "client_error",
                                                              "quota", "budget")
# When it failed (TrialResult.stage): before the trial clock started, while it ran, or while the session closed.
SETUP, TRIAL, CLOSE = "setup", "trial", "close"
VOICE_RESPONSE = "voice"  # ResponseEnded.kind of a voice run found in a continuous output stream
USAGE_REPORT = "usage"  # Diagnostic.name of usage the provider reported outside a response the link tracks
OBSERVATIONS_DIR = "observations"
TRACEBACK_FRAMES = 8


@dataclass(frozen=True)
class TrialResult:
    """How a trial ended. ``outcome`` is ``completed`` (``reason`` is scored), ``invalid`` (no result) or
    ``quota_exhausted`` (no result, and no access to the model: the account, the key or the run's budget).

    A trial without a result says why in ``kind`` and when in ``stage``:

    ========================  ==========================================================  ==================
    ``kind``                  cause                                                       the batch driver
    ========================  ==========================================================  ==================
    ``infra``                 the provider or the network failed                          repeats the trial
    ``rate_limited``          the provider limited the rate (``rate_limit``: its details) repeats the trial
    ``protocol``              the provider sent what its protocol does not allow          does not repeat it
    ``client_error``          the benchmark's or the adapter's own code failed            does not repeat it
    ``quota``, ``budget``     no credit, rejected key; the run's limit on cost or time    stops the run
    ========================  ==========================================================  ==================

    ``stop_run`` is set for the last row, and for a rate limit of a protocol whose evaluation has always
    stopped there (``TrialPolicy.rate_limit_stops_run``).
    """

    outcome: str
    reason: str
    error: str | None = None
    kind: str | None = None
    stage: str | None = None
    rate_limit: Mapping[str, Any] | None = None
    stop_run: bool = False
    engine_frames: list[str] | None = None
    provider: bool = False  # the failure came from the model's session, not from this host or its environment

    @property
    def client_error(self) -> bool:
        return self.kind == CLIENT_ERROR

    @property
    def retry(self) -> bool:
        """Whether repeating the trial can help."""
        return self.outcome == INVALID and self.kind in (INFRA, RATE_LIMITED) and not self.stop_run


class NoResult(Exception):
    """The trial ends without a result, for a reason that is not the model's."""

    def __init__(self, result: TrialResult):
        super().__init__(result.error)
        self.result = result


def budget_stop(detail: str, stage: str) -> TrialResult:
    """A limit of the run is reached."""
    return TrialResult(QUOTA_EXHAUSTED, QUOTA_EXHAUSTED, detail, BUDGET, stage, stop_run=True)


def session_failure(exc: SessionError, policy: TrialPolicy, stage: str) -> TrialResult:
    """A session failure as a trial outcome, by the adapter's classification of it (``SessionError.kind``)."""
    error = f"{type(exc).__name__}: {exc}"
    if exc.kind == "quota":
        return TrialResult(QUOTA_EXHAUSTED, QUOTA_EXHAUSTED, error, QUOTA, stage, stop_run=True)
    if exc.kind == "client":
        return TrialResult(INVALID, INVALID, error, CLIENT_ERROR, stage, engine_frames=exc.details.get("engine_frames"))
    if exc.kind == "protocol":
        return TrialResult(INVALID, INVALID, error, PROTOCOL, stage)
    limit = exc.details.get("rate_limit")
    if limit is None and exc.kind == "rate_limit":
        limit = {"where": exc.where, "code": exc.code or exc.status, "retry_after_s": exc.retry_after_s}
    if limit is not None:
        return TrialResult(INVALID, INVALID, error, RATE_LIMITED, stage, rate_limit=limit,
                           stop_run=policy.rate_limit_stops_run, provider=True)
    return TrialResult(INVALID, INVALID, error, INFRA, stage, provider=True)


async def _close(link: VoiceLink, preserve: bool) -> tuple[Usage, SessionError | None]:
    """Close the link. A provider failure found while closing is returned, with the usage it carries."""
    try:
        return await link.close(), None
    except (TimeoutError, ConnectionError) as exc:
        if not preserve:
            raise
        return Usage(complete=False), SessionError(type(exc).__name__, where="close")
    except SessionError as exc:
        usage = exc.details.get("usage")
        return (usage if isinstance(usage, Usage) else Usage(complete=False)), exc


def observed(text: str, needles: list[str]) -> bool:
    """Every needle occurs in the observation, as written or token by token."""
    hay = " ".join(text.replace('\\"', '"').replace("\\\\", "\\").split())
    return all(" ".join(n.split()) in hay or text_tiers.text_contains(hay, n) for n in needles)


class _CallQueue:
    """The tool calls waiting to be executed, in the order they were issued."""

    def __init__(self) -> None:
        self._items: collections.deque[ToolCallIssued] = collections.deque()
        self._ready = asyncio.Event()

    def put_nowait(self, issued: ToolCallIssued) -> None:
        self._items.append(issued)
        self._ready.set()

    def empty(self) -> bool:
        return not self._items

    def head(self) -> ToolCallIssued | None:
        """The next call, without taking it."""
        return self._items[0] if self._items else None

    async def get(self) -> ToolCallIssued:
        while not self._items:
            self._ready.clear()
            await self._ready.wait()
        return self._items.popleft()


class _Trial:
    """The state of one running trial; the policies' view of it and the environment's action observer."""

    def __init__(self, profile: PlatformProfile, prompts: PromptSet, card: Mapping[str, Any], env: Environment,
                 link: VoiceLink, library: ClipLibrary, out_dir: str, budget: UsdBudget | None,
                 matcher: EffectMatcher, connection_budget: ConnectionBudget | None = None):
        self.profile, self.prompts, self.card, self.env, self.link = profile, prompts, card, env, link
        self.out_dir, self.budget, self.connection_budget = out_dir, budget, connection_budget
        self.evidence = env if isinstance(env, TrialEvidence) else None
        self.policy = link.info.policy
        self.records = recording_policy(profile.recording_name())
        self.late_failure: BaseException | None = None  # a link failure after the outcome was decided
        self.cleanup_errors: dict[str, list[str]] = {}
        self._withdrawn: set[str] = set()  # calls the protocol withdrew
        self._response_t: dict[str, float] = {}  # response id -> when it began
        self._turns: list[tuple[float, tuple[str, ...]]] = []  # user turns that entered the model's context
        self._declared: Declared | None = None  # an accepted completion that was answered
        self._declared_batch: str | None = None
        self._held_observation: tuple[int | None, EnvObservation] | None = None  # of a result not yet delivered
        self.item_type = card["type"]
        self.clock = link.clock
        self.trace: TraceLog | None = None
        self.end: asyncio.Future | None = None
        self.calls = _CallQueue()
        self.running = False
        self.n_tool_calls = self.n_actions = self.n_observations = 0
        self.observation_text: str | None = None
        self._observation_sha: str | None = None
        self._deliveries: dict[str, Delivery] = {}
        self._speech: list[AgentSpeech] = []
        self._library, self._matcher = library, matcher
        self._delivery_note: Mapping[str, Any] | None = None
        self._current: ToolCallIssued | None = None  # the call being executed
        self._ticked: float | None = None  # time of the last policy tick; None while the policies do not run
        self.sim: UserSimulator | None = None
        self.triggers: TriggerPolicy | None = None
        self.term = None
        self.rem = None

    def open(self, trace: TraceLog) -> None:
        profile, card = self.profile, self.card
        self.trace = trace
        self.end = asyncio.get_running_loop().create_future()
        checks = StateChecks(card["events"], self.env, self.clock, trace, self._matcher, profile.trigger)
        options = dict(clock=self.clock, trace=trace, library=self._library, link=self.link,
                       checks=checks, profile=profile.simulator, nudge_text=self.prompts.user_nudge,
                       hears_background=self.link.info.hears_background)
        policies = policies_for(profile)
        self.sim = policies.simulator(card, **options)
        self.triggers = policies.trigger(checks, self._fire, lambda: self.observation_text)
        self.term = policies.termination(profile.termination, profile.ask, self.prompts, trace, self.policy)
        self.rem = policies.reminder(profile, self.term, trace, self.policy,
                                     busy=lambda: self.running or not self.calls.empty())

    # ------------------------------------------------------------------ the policies' view
    def _fire(self, event, at, site) -> None:
        self.rem.suppress(event["type"])
        self.sim.fire(event, at, site)

    def now(self) -> float:
        return self.clock.now()

    def activity(self) -> Activity:
        return self.link.activity()

    def unheard(self) -> list[str]:
        return self.sim.pending_inputs()

    def uncommitted_input(self) -> list[str]:
        return self.link.uncommitted_input()

    def turns_since(self, response_id: str | None) -> list[str]:
        since = self._response_t.get(response_id, float("inf"))
        user = {u.utt_id for u in self.sim.utterances if u.voice is None}
        return [u for t, utt_ids in self._turns if t > since for u in utt_ids if u in user]

    def speech_owed(self, response_id: str | None) -> bool:
        return self.link.speech_owed(response_id)

    def delivery(self, utt_id: str) -> Delivery | None:
        return self._deliveries.get(utt_id)

    def speech(self) -> list[AgentSpeech]:
        """The agent's speech for the answer window: the reported transcripts, or (protocols that declare it)
        what playback saw, as records with the same ``seq`` / ``t`` / ``duration_s``."""
        if self.policy.ask_window_speech_end == "reported_plus_duration":
            return self._speech
        return [AgentSpeech(s.start_t, seq=s.seq, duration_s=s.end_t - s.start_t) for s in self.link.speech_spans()]

    def latest_seq(self) -> int:
        return self.link.latest_seq()

    # ------------------------------------------------------------------ outcome
    def cleanup_error(self, key: str, exc: BaseException) -> None:
        # Provider messages may echo credentials. Keep only the category and operation.
        detail = type(exc).__name__
        if isinstance(exc, SessionError):
            detail += f" ({exc.kind}, {exc.where})"
        self.cleanup_errors.setdefault(key, []).append(detail)

    def finish(self, reason: str) -> None:
        if not self.end.done():
            self.link.conclude()
            self.end.set_result(reason)

    def fail(self, exc: BaseException) -> None:
        if not self.end.done():
            self.link.conclude()
            self.end.set_exception(exc)
        elif self.late_failure is None:
            self.late_failure = exc

    # ------------------------------------------------------------------ link events
    def on_link_event(self, ev: LinkEvent) -> None:
        self.term.on_event(ev)
        record = ev.trace()
        if record is not None:
            fields = record[1]
            if ev.src is not None:
                fields = {**fields, "src": ev.src}
            self.trace.log(record[0], t=ev.t, **fields)
        if isinstance(ev, ResponseBegan):
            self._response_t[ev.response_id] = ev.t
        elif isinstance(ev, InputReceived) or (isinstance(ev, InputTranscribed) and ev.committed and ev.text):
            self._turns.append((ev.t, tuple(ev.extra.get("utt_ids") or ())))
        if isinstance(ev, InputReceived) and ev.extra.get("delivery") == "full":
            self._delivered((ev.extra["utt_id"],), ev.t, self.latest_seq())
        elif isinstance(ev, AudioDelivered):
            if self.profile.audio.delivery_rule == "sent":
                self._delivered(ev.completed, ev.t, ev.seq)
        elif isinstance(ev, ClipEvent):
            self.rem.on_event(ev)
            if ev.stage == "dropped":
                self.sim.dropped(ev.utt_id)
            elif ev.stage == "first_chunk" and ev.role == "nudge":
                field = "fallback_replies.ask" if ev.utt_id.startswith("nudge-ask-") else "nudge"
                self.trace.log("policy", what="nudge_started", utt_id=ev.utt_id, field=field)
            elif ev.stage == "first_chunk":
                self.sim.first_chunk(ev.utt_id, ev.t)
        elif isinstance(ev, AgentSpeech):
            self.rem.on_event(ev)
            if ev.played:
                self._speech.append(ev)
        elif isinstance(ev, ToolCallIssued):
            self.rem.on_event(ev)
            if not ev.announced:
                self.term.on_call_issued(ev.call.name)
            if ev.dispatch:
                self.calls.put_nowait(ev)
        elif isinstance(ev, ToolCallWithdrawn):
            self._withdrawn.add(ev.call_id)
        elif isinstance(ev, ProviderErrorSeen):
            end = self.term.on_model_error(ev.error)
            if end:
                self.finish(end.reason)
        elif isinstance(ev, ResponseEnded):
            self._response_ended(ev)
        elif isinstance(ev, LinkFailed):
            self.fail(ev.error)
        else:
            self.rem.on_event(ev)
            if (isinstance(ev, Diagnostic) and ev.name == USAGE_REPORT
                    and self.policy.connection_budget_check == "response_done"):
                self.check_connection_budget()  # a response end that carried usage only

    def _delivered(self, ids, t, seq):
        for utt_id in ids:
            self._deliveries.setdefault(utt_id, Delivery(t, seq))
        self.sim.mark_delivered(ids)
        if ids and any(u.utt_id in ids for u in self.sim.opening) and all(u.delivered for u in self.sim.opening):
            self.triggers.opening_complete()

    def _response_ended(self, ev: ResponseEnded) -> None:
        if ev.failure is not None:
            return  # the link reports the failure next
        if ev.kind == VOICE_RESPONSE:  # a run of voiced audio is no model response: only the reminders see it
            self.rem.on_event(ev)
            return
        if self.budget is not None and ev.usage is not None and ev.usage.cost is not None:
            stop = self.budget.add(ev.response_id, ev.usage.cost)
            if stop:
                self.trace.log("x.runner.budget_stop", **asdict(stop))
                if stop.scope == "run":
                    self.fail(NoResult(budget_stop(f"run budget exhausted mid-episode: {stop.spent_usd} of "
                                                   f"{stop.cap_usd} USD", TRIAL)))
                else:
                    self.finish("budget")
                return
        end = self.term.on_model_error(ev.error) or self.term.on_response_done(ev)
        if end:
            self.finish(end.reason)
            return
        self.rem.on_event(ev)
        if self.policy.connection_budget_check == "response_done":
            self.check_connection_budget()

    def check_connection_budget(self) -> None:
        """End the trial without a result when the run's connection time has reached its cap."""
        if self.connection_budget is None or self.end.done():
            return
        stop = self.connection_budget.over(self.link.connection_seconds())
        if stop:
            self.trace.log("x.runner.budget_stop", **asdict(stop))
            self.fail(NoResult(budget_stop(f"run budget exhausted mid-episode: {stop.spent_conn_s} of "
                                           f"{stop.cap_conn_s} connection seconds", TRIAL)))

    # ------------------------------------------------------------------ observations
    def log_observation(self, seq: int | None, observation: EnvObservation | None, *,
                        initial: bool = False) -> None:
        """Store a new model-visible state text and make it the one ``observed_text`` triggers read.
        ``initial``: the start observation."""
        text = observation.state_text if observation is not None else None
        delivered = getattr(getattr(self.link, "session", None), "delivered_state", None)
        if text is not None and delivered is not None:
            text = delivered(text, initial=initial)  # as the session gave it to the model
        if text is None:
            return
        sha = hashlib.sha1(text.encode()).hexdigest()[:12]
        if sha != self._observation_sha:
            self.n_observations += 1
            self._observation_sha = sha
            relative = os.path.join(OBSERVATIONS_DIR, f"{self.n_observations:04d}.txt")
            os.makedirs(os.path.join(self.out_dir, OBSERVATIONS_DIR), exist_ok=True)
            with open(os.path.join(self.out_dir, relative), "w") as fh:
                fh.write(text)
            wanted = (self.card["expect"].get("ask") or {}).get("success_evidence") or []
            evidence = [s for s in wanted if observed(text, [s])]
            self.trace.log("observation", obs_id=f"obs{self.n_observations:04d}", seq=seq, sha=sha,
                           sha256=hashlib.sha256(text.encode()).hexdigest(), chars=len(text), file=relative,
                           **observation.notes, **({"evidence": evidence} if evidence else {}))
        self.observation_text = text

    # ------------------------------------------------------------------ tool calls
    def started(self, action: ActionStart) -> None:
        self.records.started(self, action)

    async def finished(self, outcome: ActionOutcome) -> bool:
        return self.records.finished(self, outcome)

    async def executor(self) -> None:
        """Runs the model's tool calls one at a time."""
        while not self.end.done():
            issued = await self.calls.get()
            if self.end.done():
                return
            if issued.call.call_id in self._withdrawn:
                self.link.call_skipped()  # withdrawn before it ran
                continue
            self.running = True
            try:
                self._delivery_note = None
                decision = await self._run_call(issued)
                if isinstance(decision, Declared):
                    self._declared, self._declared_batch = decision, issued.call.batch_id
                    self.link.hold()  # the completion stands: no further response is requested
                    decision = ToolResult(issued.call.call_id, (text_block(decision.reply),)), None, False
                if not isinstance(decision, End):
                    result, observation, respond = decision
                    content = observation.content if observation is not None else ()
                    delivery = await self.link.tool_result(
                        result, Observation(f"obs{self.n_observations + 1:04d}", content) if content else None,
                        respond=respond)
                    self.records.delivered(self, issued)
                    self.log_observation(*self._delivered_observation(delivery, issued.seq, observation))
                if self._declared is not None and not self._batch_continues():
                    decision = await self.term.finish_wait(self._declared, self, self.clock.raw)
            finally:
                self.running = False
            if isinstance(decision, End):
                self.finish(decision.reason)

    def _delivered_observation(self, delivery: str, seq: int | None,
                               observation: EnvObservation | None) -> tuple[int | None, EnvObservation | None]:
        """The observation the model has now been given. A session that answers calls in batches holds
        results back: an observation counts once its batch went out, and only the newest of the batch."""
        if delivery == "held":
            if observation is not None:
                self._held_observation = seq, observation
            return seq, None
        held, self._held_observation = self._held_observation, None
        if delivery == "withdrawn" or observation is None:
            return held or (seq, None)
        return seq, observation

    def _batch_continues(self) -> bool:
        """Whether the next queued call belongs to the batch of the accepted completion."""
        head = self.calls.head()
        return (head is not None and self._declared_batch is not None
                and head.call.batch_id == self._declared_batch)

    async def _run_call(self, issued: ToolCallIssued) -> End | tuple[ToolResult, EnvObservation | None, bool]:
        call, seq = issued.call, issued.seq
        self.n_tool_calls += 1
        rejection = self.records.request(self, call)
        if rejection is not None:
            return rejection
        if self._declared is not None:  # the rest of the batch of an accepted completion is not executed
            return ToolResult(call.call_id, (text_block(self.policy.finish_skip_reply or ""),)), None, False
        if call.malformed is not None:
            self.trace.log("parse_error", seq=seq, tool=call.name, arguments=call.arguments, error=call.malformed,
                           call_id=call.call_id, response_id=call.response_id)
            decision = self.term.on_malformed_call(call)
            if isinstance(decision, End):
                return decision
            return ToolResult(call.call_id, (text_block(decision.text),)), None, decision.respond
        self.term.on_call_executed(call.name)
        if call.name == FINISH_TOOL_NAME:
            self.triggers.consider()
            try:
                arguments = json.loads(call.arguments)
            except ValueError:
                arguments = {"raw": call.arguments}
            declared = await self.term.await_speech(call, seq, self, self.clock.raw)
            self.records.finish(self, call, seq, arguments)
            decision = await self.term.on_finish(seq, self, self.clock.raw, declared=declared,
                                                 response_id=call.response_id)
            if isinstance(decision, Reply):
                text = self.records.reply(decision.text)
                return ToolResult(call.call_id, (text_block(text),)), None, decision.respond
            return decision
        self.term.on_task_call()
        self.rem.on_task_call()
        self._current = issued
        execution = await self.env.execute(call, self)
        if self.evidence is not None and self.evidence.end_reason:
            return End(self.evidence.end_reason)
        self._delivery_note = self.records.note(execution)
        if execution.rejected is not None:
            r = execution.rejected
            self.trace.log("parse_error", seq=seq, error=r.error, tool=r.name, arguments=r.arguments)
        return self.term.after_call(seq) or (execution.result, execution.observation, True)

    # ------------------------------------------------------------------ the policy tick
    def tick(self, now: float) -> None:
        """The policies' tick. The link calls it right after it advanced playback to ``now``, so "the agent
        is speaking" and "it is quiet" are judged on the playback state of this instant."""
        if self._ticked is None:
            return
        last, self._ticked = self._ticked, now
        a = self.link.activity()
        if a.playing:
            self.rem.on_playing(now)
        if self.policy.ask_window_speech_end == "playback_projected":
            self.rem.ask.speech_end = a.last_playback_t  # the last time samples were actually played
        if self.policy.connection_budget_check == "tick":
            self.check_connection_budget()
        quiet = not (a.playing or a.response_active or a.response_requested or a.continuation_pending
                     or a.user_speaking or a.output_pending or self.running or not self.calls.empty())
        window_was_open = self.term.window.open
        end = self.term.on_tick(now, quiet, self)
        if end:
            self.finish(end.reason)
        if self.term.accepted:
            return
        speak = self.rem.on_tick(now, now - last, quiet, self, window_was_open=window_was_open)
        if speak is None:
            return
        if speak.kind == "nudge":
            self.sim.nudge()
            return
        end = self.term.on_idle_turn()
        if end:
            self.finish(end.reason)
        else:
            self.sim.reply()

    # ------------------------------------------------------------------ running
    def _background_failure(self) -> BaseException | None:
        """The first exception of a simulator, trigger or environment task."""
        tasks = [*self.sim.tasks, *self.triggers.tasks, *self.env.tasks()]
        return next((t.exception() for t in tasks if t.done() and not t.cancelled() and t.exception() is not None),
                    None)

    async def run(self) -> str:
        """Run until the outcome is decided; returns the end reason."""
        termination = self.profile.termination
        executor = asyncio.create_task(self.executor())
        executor.add_done_callback(lambda t: None if t.cancelled() or t.exception() is None
                                   else self.fail(t.exception()))
        self._ticked = self.clock.raw()
        try:
            while not self.end.done():
                if self.evidence is not None and (reason := self.evidence.end_reason):
                    self.finish(reason)
                    break
                error = self._background_failure()
                if error is not None:
                    if isinstance(error, (SimulatorError, EnvironmentFailure, SessionError, TimeoutError, ConnectionError)):
                        raise error
                    raise SimulatorError(f"user simulator task failed: {type(error).__name__}: {error}") from error
                await asyncio.wait({self.end}, timeout=termination.watchdog_poll_s)
            reason = self.end.result()
            if termination.live_during_cancel_wait and self.policy.cancel_at_end:
                await self.link.settle_response(termination.cancel_wait_s, reason)
            if (not termination.preserve_after_cleanup_error and self.policy.late_failure_overrides_outcome
                    and self.late_failure is not None):
                raise self.late_failure
            return reason
        finally:
            self._ticked = None
            executor.cancel()
            await asyncio.gather(executor, return_exceptions=True)
            try:
                await self.link.freeze()
            except (SessionError, TimeoutError, ConnectionError) as exc:
                if not termination.preserve_after_cleanup_error:
                    raise
                self.cleanup_error("session_cleanup_error", exc)


class Runner:
    """Runs trials under one platform profile."""

    def __init__(self, profile: PlatformProfile):
        self.profile = profile
        self._prompts: dict[str, PromptSet] = {}

    def prompts(self, language: str) -> PromptSet:
        if language not in self._prompts:
            self._prompts[language] = load_prompts(self.profile.prompts, language)
        return self._prompts[language]

    async def run_trial(self, card: Mapping[str, Any], *, session: AgentSession | None = None, env: Environment,
                        library: ClipLibrary, out_dir: str | os.PathLike[str],
                        effect_field_tiers: Mapping[str, Any] | None = None,
                        ledger: str | os.PathLike[str] | None = None, timeout_s: float | None = None,
                        meta: Mapping[str, Any] | None = None, voice_link: VoiceLink | None = None) -> TrialResult:
        """Run one trial of ``card`` and write its directory ``out_dir``.

        Supply an unstarted local ``session`` or a ``voice_link`` that owns it. The link supplies the
        session metadata when both are given. ``env`` is the item's environment, not yet reset.
        ``library``: the clips of the item's voice. ``effect_field_tiers``: the dataset table that says which
        effect fields are compared as text (used by trigger conditions on effects). ``ledger``: the run's
        ledger file (:mod:`duplexcua.runner.budget`); without it nothing is counted and no cap applies.
        ``meta``: provenance to store in ``meta.json``.

        Only staged recording produces setup evidence for an environment failure before the clock starts.
        """
        if voice_link is None and session is None:
            raise ValueError("a session or a voice link is required")
        info = voice_link.info if voice_link is not None else session.info
        profile, out_dir = self.profile, os.fspath(out_dir)
        os.makedirs(out_dir, exist_ok=True)
        prompts = self.prompts(card["language"])
        started_utc = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        probes = env.probes()
        validation = policies_for(profile).validate
        if profile.trigger.policy == "operation":
            validation(card["events"], getattr(env, "reader_events", frozenset()))
        else:
            validation(card["events"], *(probes.names() if probes else (frozenset(), frozenset())))
        budget = connection_budget = None
        if ledger is not None and info.usage_unit == "tokens_usd":
            budget = UsdBudget(ledger, card["item_id"], profile.budget.trial_cap_usd, profile.budget.run_cap_usd)
            spent = budget.exhausted_before_start()
            if spent:
                return budget_stop(spent, SETUP)
        if ledger is not None:
            connection_budget = ConnectionBudget(ledger, card["item_id"], profile.budget.run_cap_conn_s)
            spent = connection_budget.exhausted_before_start()
            if spent:
                return budget_stop(spent, SETUP)
        clock = voice_link.clock if voice_link is not None else Clock()
        link = voice_link if voice_link is not None else LocalVoiceLink.from_profile(
            session, clock, profile.audio, Path(out_dir))
        trial = _Trial(profile, prompts, card, env, link, library, out_dir, budget,
                       EffectMatcher(effect_field_tiers or {}), connection_budget)
        trace = None
        failures = []
        result = None
        try:
            try:
                reset = await env.reset(out_dir)
                first = await env.observe() if profile.initial_observation else None
                initial = None
                if first is not None:
                    text = prompts.start_observation(reset.identity.get("start_url", ""), first.content[0].text)
                    initial = Observation("obs0001", (text_block(text), *first.content[1:]))
                if connection_budget is not None:
                    connection_budget.start()
                record = await link.start(SessionConfig(
                    instructions=prompts.system_instructions(env.context()),
                    tools=(*prompts.tools_for(info.protocol, env.tools()), prompts.finish_tool_spec()),
                    initial_observation=initial,
                    observations=profile.observations, language=card["language"],
                    options={"call_running": prompts.call_running,
                             **prompts.protocol_options.get(info.protocol, {})}))
            except SessionError as exc:
                return session_failure(exc, info.policy, SETUP)
            clock.start()
            capabilities = [CAP_PLAYBACK] + ([CAP_INPUT_RECEIPTS]
                                             if info.turn_detection in ("server", "client", "transcript")
                                             else [])
            trace = TraceLog(os.path.join(out_dir, "trace.jsonl"),
                             TraceHeader(profile.suite, card["item_id"], t0_utc=started_utc,
                                         adapter=info.protocol, capabilities=tuple(capabilities)), clock)
            trial.open(trace)
            env.attach(trace, clock)
            trial.sim.start()
            trial.triggers.start()
            trial.log_observation(0, first, initial=True)
            link.open(trial.on_link_event, trial.tick)
            result = await self._supervise(trial, trace,
                                           timeout_s or card.get("timeout_s") or profile.termination.timeout_s)
            end_fields = trial.records.end(trial, result)
            trace.log("episode_end", reason=result.reason, n_tool_calls=trial.n_tool_calls, **end_fields,
                      n_actions=trial.n_actions, n_audio_units=link.seq)
            trial.sim.stop()
            trial.triggers.stop()

            async def collect() -> FinalState:
                try:
                    await env.detach()
                    return await env.collect_final_state()
                except (EnvironmentFailure, TimeoutError, ConnectionError) as exc:
                    if not profile.termination.retry_request_errors:
                        raise
                    failures.append(f"final collection: {type(exc).__name__}: {exc}")
                    return FinalState(clock.now(), state={"collect_ok": False, "collect_errors": list(failures)})

            (usage, close_failure), final = await asyncio.gather(
                _close(link, profile.termination.preserve_after_cleanup_error), collect())
            if trial.evidence is not None:
                problem = trial.evidence.evidence_error(final, trace.events)
                if problem and not failures:
                    failures.append(problem)
            if profile.termination.preserve_after_cleanup_error:
                for error in (trial.late_failure, close_failure):
                    if error is not None:
                        trial.cleanup_error("session_cleanup_error", error)
            elif (close_failure is not None and info.policy.late_failure_overrides_outcome
                  and result.outcome == COMPLETED):
                result = session_failure(close_failure, info.policy, CLOSE)
        except (EnvironmentFailure, TimeoutError, ConnectionError) as exc:
            if trace is not None or not trial.records.record_setup_failure:
                raise
            # A guest setup failure needs a trace even though the model never connected.
            clock.start()
            trace = TraceLog(os.path.join(out_dir, "trace.jsonl"),
                             TraceHeader(profile.suite, card["item_id"], t0_utc=started_utc,
                                         adapter=info.protocol), clock)
            trial.trace = trace
            reset, record, usage = ResetInfo(), SessionRecord("", None, ""), Usage(complete=False)
            reason = str(exc) or type(exc).__name__
            fields = {"what": "setup_failed", "failure_kind": "infra_error", "model_started": False}
            if isinstance(exc, SetupInvalid):
                fields.update(what="setup_invalid", failure_kind="setup_initial_checks_failed",
                              initial_checks_passed=False, failed_initial_checks=exc.failed_checks)
            trace.log("infra_failure", error=reason, **fields)
            result = TrialResult(INVALID, INVALID, reason, INFRA, SETUP)
            trace.log("episode_end", reason=INVALID, failure_kind=fields["failure_kind"])
            final = FinalState(clock.now(), state={"collect_ok": False, "collect_errors": [reason]})
        finally:
            try:
                if connection_budget is not None:
                    connection_budget.add(link.connection_seconds())
            finally:
                try:
                    await env.close()
                except (EnvironmentFailure, TimeoutError, ConnectionError) as exc:
                    if result is None or not profile.termination.preserve_after_cleanup_error:
                        raise
                    trial.cleanup_error("environment_cleanup_error", exc)
                finally:
                    if trace is not None:
                        trace.close()
        if failures and result.outcome == COMPLETED:
            result = TrialResult(INVALID, INVALID, failures[0], INFRA, CLOSE)
        evidence = trial.records.finalize(trial, result, failures)
        with open(os.path.join(out_dir, "final_state.json"), "w") as fh:
            json.dump(final.to_json(), fh, ensure_ascii=False, indent=1)
        from duplexcua import __version__
        from duplexcua.api import item_digest

        record_meta = {
            "version": 1, "item_id": card["item_id"], "task_id": card.get("task_id"), "item_type": card["type"],
            "item_digest": item_digest(card), "item_language": card["language"], "language": card["language"],
            "adapter": info.protocol, "model": record.model, "observation": "text",
            "outcome": result.outcome, "end_reason": result.reason, "error": result.error,
            "failure_kind": result.kind, "failure_stage": result.stage, "rate_limit": result.rate_limit,
            "started_utc": started_utc, "t0_monotonic": clock.t0, "code_version": __version__,
            "audio": {"voice": os.path.basename(library.directory), **library.describe()},
            "profile": asdict(profile), "session": asdict(record),
            "usage": {"tokens": dict(usage.tokens), "cost": usage.cost, "currency": usage.currency,
                      "n_responses": link.n_responses},
            "environment": asdict(reset), **(meta or {}), **evidence, **trial.cleanup_errors}
        for field, value in (trial.evidence.trial_metadata if trial.evidence else {}).items():
            if field in record_meta or field == "clock_sync":
                raise ValueError(f"environment metadata conflicts with trial field {field}")
            record_meta[field] = value
        if isinstance(link, ClockSync):
            record_meta["clock_sync"] = dict(link.clock_sync)
        with open(os.path.join(out_dir, "meta.json"), "w") as fh:
            json.dump(record_meta, fh, ensure_ascii=False, indent=1, default=str)
        return result

    @staticmethod
    def _client_error(trace: TraceLog, exc: Exception) -> TrialResult:
        """A defect of the benchmark's or the adapter's own code: no result, and repeating would not help."""
        source = exc.__cause__ or exc
        frames = [f"{os.path.basename(f.filename)}:{f.lineno} in {f.name}"
                  for f in traceback.extract_tb(source.__traceback__)[-TRACEBACK_FRAMES:]]
        error = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, SessionError):
            frames = exc.details.get("engine_frames") or frames
        trace.log("x.runner.client_error", error=error, traceback=frames)
        return TrialResult(INVALID, INVALID, error, CLIENT_ERROR, TRIAL)

    async def _supervise(self, trial: _Trial, trace: TraceLog, timeout_s: float) -> TrialResult:
        """Run the trial to its end reason and map failures to outcomes."""
        deadline = asyncio.timeout(timeout_s)
        try:
            async with deadline:
                return TrialResult(COMPLETED, await trial.run())
        except TimeoutError as exc:
            if deadline.expired() or not self.profile.termination.retry_request_errors:
                return TrialResult(COMPLETED, "timeout")
            failure = TrialResult(INVALID, INVALID, f"request timeout: {str(exc) or 'TimeoutError'}", INFRA, TRIAL)
        except (EnvironmentFailure, ConnectionError) as exc:
            if isinstance(exc, ConnectionError) and not self.profile.termination.retry_request_errors:
                return self._client_error(trace, exc)
            failure = TrialResult(INVALID, INVALID, str(exc) or type(exc).__name__, INFRA, TRIAL)
        except SessionError as exc:
            if exc.kind == "client":
                return self._client_error(trace, exc)
            failure = session_failure(exc, trial.policy, TRIAL)
        except NoResult as exc:
            failure = exc.result
        except Exception as exc:
            return self._client_error(trace, exc)
        if failure.rate_limit:
            trace.log("x.runner.rate_limited", **failure.rate_limit)
        trace.log("infra_failure", outcome=failure.outcome, error=failure.error)
        return failure
