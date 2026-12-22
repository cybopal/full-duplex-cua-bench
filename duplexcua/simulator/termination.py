"""Termination policies: when a trial ends, other than by its deadline.

``Finish``
    The agent declared completion with the finish tool. While the user still has speech the model has not
    received, the declaration is only recorded and the agent is told to listen. In an ask item, a declaration
    inside the answer window (:class:`AnswerWindow`) keeps the trial open. Otherwise the agent's audio is
    allowed to end (at most ``finish_drain_s``) and the trial ends as ``terminate``.
``AnswerWindow``
    After the question of an ask item was delivered the agent has ``deadline_s`` to start answering, and every
    speech begun by then extends the window to its end plus ``span_s``. When the window has passed and the model
    is quiet the trial ends as ``terminate``, unless the user still has unheard speech.
``IdleTurns``, ``Stuck``, ``NoProgress``, ``FailedResponses``, ``MalformedCalls``
    Counters that end a trial that goes nowhere: as ``idle``, ``stuck``, ``no_progress`` or ``error``.

A protocol may declare variations of these rules (:class:`~duplexcua.api.TrialPolicy`).
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Callable

from duplexcua.agents.prompts import FINISH_TOOL_NAME, PromptSet
from duplexcua.api import ActionOutcome, AskProfile, ModelError, TerminationProfile, ToolCall, TraceSink, TrialPolicy
from duplexcua.runner.events import LinkEvent, PlaybackEnded, ResponseBegan, ResponseEnded

from .view import ASK, INTERJECTION_ID, TrialView

SPEECH_END_PROXY = "speech_end_plus_span"  # how the end of an answer is estimated while the trial runs
MALFORMED_CALL_REPLY = "Invalid action, please try again."
TERMINAL_MODEL_ERRORS = ("refusal", "content")  # outcomes of the model that end the trial as ``error``


@dataclass(frozen=True)
class End:
    """The trial ends with this reason."""

    reason: str


@dataclass(frozen=True)
class Reply:
    """Answer the call with ``text`` instead of executing it. ``respond`` False: do not make a continuation
    due for this result."""

    text: str
    respond: bool = True


class AnswerWindow:
    """The answer window of an ask item (module docstring). ``until`` is its end while it is open."""

    def __init__(self, profile: AskProfile, trace: TraceSink):
        self.profile, self.trace = profile, trace
        self.until: float | None = None

    @property
    def open(self) -> bool:
        return self.until is not None

    def clear(self) -> None:
        self.until = None

    def consider(self, seq: int | None, view: TrialView, at: float | None = None) -> bool:
        """True while a delivered question may still be answered; opens or extends the window. ``at``: the trial
        time the question is decided for (default: now)."""
        if not self.profile.answer_window or view.item_type != ASK:
            return False
        delivered = view.delivery(INTERJECTION_ID)
        if delivered is None:
            return False
        deadline = delivered.t + self.profile.deadline_s
        speech = [s for s in view.speech() if (-1 if s.seq is None else s.seq) >= delivered.seq and s.t <= deadline]
        until = max([deadline] + [s.t + s.duration_s + self.profile.span_s for s in speech])
        if (view.now() if at is None else at) >= until:
            return False
        if self.until != until:
            self.until = until
            self.trace.log("policy", what="answer_wait_for_ask", seq=seq, answer_deadline=round(deadline, 3),
                           until=round(until, 3), runtime_proxy=SPEECH_END_PROXY)
        return True

    def on_tick(self, now: float, quiet: bool, view: TrialView) -> End | None:
        if self.until is None:
            return None
        if quiet and now >= self.until and not self.consider(view.latest_seq(), view):
            if view.unheard():
                self.until = None
            else:
                return End("terminate")
        return None


@dataclass(frozen=True)
class Declared:
    """The agent's completion was accepted at trial time ``t`` and is answered with ``reply``; the trial ends
    after the protocol's grace and drain (:meth:`WebTermination.finish_wait`)."""

    t: float
    reply: str


class MalformedCalls:
    """Malformed tool calls in a row. One that cannot be answered ends the trial at once."""

    def __init__(self, limit: int, reply: str):
        self.limit, self.reply, self.count = limit, reply, 0

    def on_valid_call(self) -> None:
        self.count = 0

    def on_malformed_call(self, call: ToolCall) -> Reply | End:
        self.count += 1
        if not call.answerable or self.count >= self.limit:
            return End("error")
        return Reply(self.reply)


class IdleTurns:
    """Speak turns in a row, each answered by the user, without a task call in between."""

    def __init__(self, limit: int):
        self.limit, self.count = limit, 0

    def reset(self) -> None:
        self.count = 0

    def on_idle_turn(self) -> End | None:
        self.count += 1
        return End("idle") if self.count >= self.limit else None


class FailedResponses:
    """Failed responses in a row."""

    def __init__(self, limit: int, trace: TraceSink):
        self.limit, self.trace, self.count = limit, trace, 0

    def on_response_done(self, ev: ResponseEnded) -> End | None:
        if ev.status != "failed":
            self.count = 0
            return None
        self.count += 1
        if self.count >= self.limit:
            self.trace.log("error", error=f"{self.count} failed responses: {json.dumps(ev.details)}")
            return End("error")
        return None


class Stuck:
    """The same failing tool call (tool and arguments) again and again."""

    def __init__(self, max_repeated: int, max_same: int, trace: TraceSink):
        self.max_repeated, self.max_same, self.trace = max_repeated, max_same, trace
        self.key: tuple[str, str] | None = None
        self.repeats = 0
        self.counts: dict[tuple[str, str], int] = {}

    def on_action(self, outcome: ActionOutcome) -> None:
        if outcome.ok:
            self.repeats = 0
            return
        key = (outcome.name, json.dumps(outcome.arguments, sort_keys=True, ensure_ascii=False))
        self.repeats = self.repeats + 1 if key == self.key else 1
        self.key = key
        self.counts[key] = self.counts.get(key, 0) + 1

    def check(self, seq: int | None) -> End | None:
        if self.key is None or not (self.repeats >= self.max_repeated
                                    or self.counts.get(self.key, 0) >= self.max_same):
            return None
        self.trace.log("stuck", seq=seq, tool=self.key[0], repeats=self.repeats, total=self.counts.get(self.key))
        return End("stuck")


class NoProgress:
    """Identical successful actions in a row, each leaving the page as the one before left it."""

    def __init__(self, limit: int, wait_actions: frozenset[str], trace: TraceSink):
        self.limit, self.wait_actions, self.trace = limit, wait_actions, trace
        self.hit = False
        self.reset()

    def reset(self) -> None:
        self.key, self.page, self.repeats = None, None, 0

    def on_action(self, outcome: ActionOutcome, seq: int | None) -> bool:
        """True from the ``limit``-th repeat on: no further action should run."""
        if not outcome.ok or outcome.page is None or outcome.action in self.wait_actions:
            self.reset()
            return False
        key = (outcome.name, outcome.action, json.dumps(outcome.arguments, sort_keys=True, ensure_ascii=False))
        page = (outcome.page.url, outcome.page.screen_sha)
        self.repeats = self.repeats + 1 if (key, page) == (self.key, self.page) else 1
        self.key, self.page = key, page
        if self.repeats == self.limit:
            self.trace.log("stuck", seq=seq, reason="no_progress_repeat", repeats=self.repeats, tool=outcome.name,
                           action=outcome.action, arguments=outcome.arguments, url=page[0], sha=page[1])
        if self.repeats >= self.limit:
            self.hit = True
        return self.hit


class WebTermination:
    """The Web suite's termination policy: the classes above behind one object."""

    def __init__(self, profile: TerminationProfile, ask: AskProfile, prompts: PromptSet, trace: TraceSink,
                 policy: TrialPolicy = TrialPolicy()):
        self.profile, self.prompts, self.trace, self.policy = profile, prompts, trace, policy
        self.malformed = MalformedCalls(policy.malformed_call_limit,
                                        policy.malformed_call_reply or MALFORMED_CALL_REPLY)
        self.window = AnswerWindow(ask, trace)
        self.idle = IdleTurns(profile.max_idle_turns)
        self.failed = FailedResponses(profile.max_failed_responses, trace)
        self.stuck = Stuck(profile.max_repeated_errors, profile.max_same_errors, trace)
        self.no_progress = NoProgress(profile.max_no_progress, profile.wait_actions, trace)

    accepted = False

    def on_event(self, ev: LinkEvent) -> None:
        pass

    def on_call_issued(self, name: str) -> None:
        """The model issued a call: a task call ends a run of idle turns."""
        if name != FINISH_TOOL_NAME and self.policy.idle_reset_at == "arrival":
            self.idle.reset()

    def on_call_executed(self, name: str) -> None:
        """A well-formed call is about to be executed."""
        self.malformed.on_valid_call()
        if name != FINISH_TOOL_NAME and self.policy.idle_reset_at == "execution":
            self.idle.reset()

    def on_malformed_call(self, call: ToolCall) -> Reply | End:
        return self.malformed.on_malformed_call(call)

    def on_model_error(self, error: ModelError | None) -> End | None:
        """An outcome of the model itself: a refusal or a content decision ends the trial as ``error``."""
        return End("error") if error is not None and error.kind in TERMINAL_MODEL_ERRORS else None

    def on_task_call(self) -> None:
        """A task call is about to run: a completion declared before it no longer holds."""
        self.window.clear()

    async def await_speech(self, call: ToolCall, seq: int | None, view: TrialView,
                           raw_now: Callable[[], float]) -> float:
        """The agent called the finish tool: wait for the speech the completion must not cut short
        (``TrialPolicy.finish_speech_wait_s``). Returns the trial time of the declaration."""
        declared = view.now()
        wait_s = self.policy.finish_speech_wait_s
        if wait_s:
            deadline = raw_now() + wait_s
            while view.speech_owed(call.response_id) and raw_now() < deadline:
                await asyncio.sleep(self.profile.drain_poll_s)
            if view.speech_owed(call.response_id):
                self.trace.log("x.runner.finish_wait_timeout", seq=seq, response_id=call.response_id,
                               waited_s=wait_s)
        return declared

    def _user_pending(self, seq: int | None, view: TrialView, response_id: str | None) -> bool:
        """Whether user speech holds the completion back (``TrialPolicy.finish_input_rule``)."""
        pending = list(view.unheard())
        if self.policy.finish_input_rule == "committed":
            pending = list(dict.fromkeys(pending + list(view.uncommitted_input())
                                         + list(view.turns_since(response_id))))
        if pending:
            self.trace.log("policy", what="answer_while_user_speaking", seq=seq, utt_ids=pending)
        return bool(pending)

    async def on_finish(self, seq: int | None, view: TrialView, raw_now: Callable[[], float], *,
                        declared: float | None = None, response_id: str | None = None) -> Reply | End | Declared:
        """The agent called the finish tool (module docstring). ``raw_now`` returns the unrounded trial time,
        ``declared`` is the time the answer window is decided for, ``response_id`` the declaring response."""
        if self._user_pending(seq, view, response_id):
            return Reply(self.prompts.finish_pending)
        was_open = self.window.open
        if self.window.consider(seq, view, at=declared):
            return Reply(self.prompts.finish_ask_open, respond=not was_open)
        if self.policy.finish_reply is not None:
            return Declared(raw_now(), self.policy.finish_reply)
        await self._drain(view, raw_now, self.profile.drain_poll_s)
        if self.policy.finish_input_rule == "committed" and self._user_pending(seq, view, response_id):
            return Reply(self.prompts.finish_pending)  # the user spoke while the audio ended
        return End("terminate")

    async def _drain(self, view: TrialView, raw_now: Callable[[], float], poll_s: float) -> None:
        """Let the agent's audio end, as the protocol's ``finish_drain`` says."""
        if self.policy.finish_drain == "none":
            return
        deadline = raw_now() + self.profile.finish_drain_s if self.policy.finish_drain == "bounded" else None
        while view.activity().playing and (deadline is None or raw_now() < deadline):
            await asyncio.sleep(poll_s)

    async def finish_wait(self, declared: Declared, view: TrialView, raw_now: Callable[[], float]) -> End:
        """After an accepted completion that was answered: wait out the grace time counted from the completion
        call, then let the agent's audio end."""
        until = declared.t + self.policy.finish_grace_s
        self.trace.log("x.runner.finish_grace", grace_s=self.policy.finish_grace_s, until=until)
        while raw_now() < until:
            await asyncio.sleep(self.profile.grace_poll_s)
        await self._drain(view, raw_now, self.profile.grace_poll_s)
        return End("terminate")

    def on_action(self, outcome: ActionOutcome, seq: int | None) -> bool:
        """One action ended at the application. True: run nothing further for this call."""
        self.stuck.on_action(outcome)
        return self.no_progress.on_action(outcome, seq)

    def after_call(self, seq: int | None) -> End | None:
        """A tool call has been executed."""
        end = self.stuck.check(seq)
        if end:
            return end
        return End("no_progress") if self.no_progress.hit else None

    def on_response_done(self, ev: ResponseEnded) -> End | None:
        return self.failed.on_response_done(ev)

    def on_idle_turn(self) -> End | None:
        return self.idle.on_idle_turn()

    def on_tick(self, now: float, quiet: bool, view: TrialView) -> End | None:
        return self.window.on_tick(now, quiet, view)


class AcceptedThenPlayed:
    """A finish is a tool result. Only the next response, played in full, may end the trial."""

    def __init__(self, profile: TerminationProfile, ask: AskProfile, prompts: PromptSet, trace: TraceSink,
                 policy: TrialPolicy, *, allow_empty: bool = False):
        self.trace = trace
        self.window = AnswerWindow(ask, trace)
        self.allow_empty = allow_empty
        self.grace_s = policy.finish_grace_s
        self.drain = policy.finish_drain
        self.grace_until: float | None = None
        self.accepted = False
        self.response_id: str | None = None
        self.completed = self.played = self.interrupted = False
        self.call_id: str | None = None

    def on_event(self, ev: LinkEvent) -> None:
        if not self.accepted:
            return
        if isinstance(ev, ResponseBegan) and self.response_id is None:
            self.response_id = ev.response_id
        if isinstance(ev, PlaybackEnded) and self.response_id is not None and ev.response_id == self.response_id:
            self.played |= ev.reason == "finished"
            self.interrupted |= ev.reason == "interrupted"

    def on_response_done(self, ev: ResponseEnded) -> End | None:
        if ev.status == "failed":
            return End("error")
        if self.accepted and ev.response_id == self.response_id:
            self.completed = ev.status == "completed"
        return None

    def on_tick(self, now: float, quiet: bool, view: TrialView) -> End | None:
        a = view.activity()
        if self.accepted and self.grace_s:
            if self.grace_until is None and not a.calls_open:
                self.grace_until = now + self.grace_s
            if self.grace_until is not None and now >= self.grace_until and (self.drain == "none" or not a.playing):
                return End("terminate")
            return None
        if (self.accepted and self.completed and (self.played or self.allow_empty) and not self.interrupted
                and not a.response_active
                and not a.playing and not a.calls_open and not a.input_pending and not view.unheard()):
            return End("terminate")
        return None

    async def await_speech(self, call: ToolCall, seq, view, raw_now):
        self.call_id = call.call_id
        return view.now()

    async def on_finish(self, seq, view, raw_now, *, declared=None, response_id=None) -> Reply:
        pending = list(dict.fromkeys([*view.activity().input_pending, *view.unheard()]))
        self.accepted = not pending
        self.grace_until = None
        self.response_id = None
        self.played = self.interrupted = self.completed = False
        self.trace.log("policy", what="finish_accepted" if self.accepted else "finish_blocked",
                       call_id=self.call_id, pending_inputs=pending)
        return Reply(json.dumps({"accepted": self.accepted, "pending_inputs": pending}))

    def on_model_error(self, error: ModelError | None) -> End | None:
        return End("error") if error else None

    def on_malformed_call(self, call: ToolCall) -> Reply:
        return Reply(call.malformed or MALFORMED_CALL_REPLY)

    def on_action(self, outcome: ActionOutcome, seq: int | None) -> bool:
        return False

    def on_task_call(self) -> None:
        self.accepted = False

    def on_call_issued(self, name: str) -> None:
        self.accepted = False

    def on_call_executed(self, name: str) -> None:
        pass

    def after_call(self, seq: int | None) -> None:
        pass
