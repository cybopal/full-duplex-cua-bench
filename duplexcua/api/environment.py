"""The environment interface: the application world an agent acts in during one trial.

An :class:`Environment` resets the world, offers tools, executes the agent's tool calls, reports the
model-visible state, samples application state for the trace, answers the trigger policy's questions about the
current page, and collects the final state when the trial is over.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, Sequence, runtime_checkable

from .agent import ContentBlock, ToolCall, ToolResult, ToolSpec


class EnvironmentFailure(RuntimeError):
    """A failed environment attempt. Keep evidence and retry with a fresh environment."""


class SetupInvalid(EnvironmentFailure):
    """The initial state does not meet the task's checks. Do not start the model."""

    def __init__(self, failed_checks: list[str]):
        super().__init__("setup_initial_checks_failed")
        self.failed_checks = failed_checks


@runtime_checkable
class TrialEvidence(Protocol):
    """Optional environment evidence and early termination signal."""

    @property
    def end_reason(self) -> str | None: ...

    @property
    def trial_metadata(self) -> Mapping[str, Any]: ...

    def evidence_error(self, final: FinalState, events: Sequence[Mapping[str, Any]]) -> str | None:
        """Return a reason when this attempt cannot be counted."""


class SuiteUnavailable(RuntimeError):
    """This release cannot run the suite. The message is meant for the user."""


class TraceSink(Protocol):
    """Where an environment writes its trace events. ``t`` defaults to the current trial time."""

    def log(self, kind: str, t: float | None = None, **fields: Any) -> Mapping[str, Any]: ...


class TrialClock(Protocol):
    """The trial clock: seconds since the opening clip started."""

    def now(self) -> float: ...  # rounded to milliseconds

    def raw(self) -> float: ...


class ActionGate(Protocol):
    """Held by every agent action while it runs, and by a trigger's last check before the user speaks, so that
    no action runs between the check and the decision."""

    async def acquire(self) -> bool: ...

    def release(self) -> None: ...

    async def __aenter__(self) -> None: ...

    async def __aexit__(self, *exc: object) -> None: ...


@dataclass(frozen=True)
class EnvObservation:
    """The state an environment shows the model.

    ``content`` is what the model is given (empty when the tool result itself carries the state). ``state_text``
    is the part that describes the application state: it is stored under ``observations/`` and is what
    ``observed_text`` triggers read. None when nothing of the state was shown.
    """

    content: tuple[ContentBlock, ...]
    state_text: str | None = None
    notes: Mapping[str, Any] = field(default_factory=dict)  # further fields of the trace's observation event


@dataclass(frozen=True)
class ActionStart:
    """A tool call that is about to reach the application."""

    name: str  # tool name
    action: str  # normalised action name
    arguments: Any
    state_changing: bool


@dataclass(frozen=True)
class PageIdentity:
    """What the application showed after an action; two equal identities mean the action changed nothing."""

    url: str
    screen_sha: str


@dataclass(frozen=True)
class ActionOutcome:
    """How one tool call ended at the application.

    ``n_actions`` is the number of successful actions so far, this one included. ``page`` is None when the state
    after the action could not be captured (an open dialog), or when the action failed.
    """

    name: str
    action: str
    arguments: Any
    state_changing: bool
    error: str | None = None
    n_actions: int = 0
    url: str | None = None
    page: PageIdentity | None = None
    screenshot: str | None = None  # path relative to the trial directory
    dialog_open: bool = False
    locator: str | None = None  # how the executor addressed the element of a click, when it reports it

    @property
    def ok(self) -> bool:
        return self.error is None


class ActionObserver(Protocol):
    """Called by :meth:`Environment.execute` around a call that reaches the application. ``finished`` runs while
    the action gate is still held; a true result tells the environment to do nothing further for this call."""

    def started(self, action: ActionStart) -> None: ...

    async def finished(self, outcome: ActionOutcome) -> bool: ...


@dataclass(frozen=True)
class Rejection:
    """A call that never reached the application (arguments that are not JSON, an unknown tool)."""

    name: str
    arguments: Any
    error: str


@dataclass(frozen=True)
class Execution:
    """What :meth:`Environment.execute` returns."""

    result: ToolResult
    observation: EnvObservation | None = None  # the model-visible state after the call, if it produced one
    rejected: Rejection | None = None
    notes: tuple[Mapping[str, Any], ...] = ()


@dataclass(frozen=True)
class StateSample:
    """One sample of the application state. ``ok`` False: the sample failed and its changes are unknown."""

    ok: bool
    seq: int
    start_t: float
    end_t: float
    complete: bool = True


@dataclass(frozen=True)
class RuleValue:
    """The value of one page condition: True, False, or None when it could not be determined."""

    value: bool | None
    reason: str | None = None
    url: str | None = None
    evidence: Any = None


@dataclass(frozen=True)
class PageRead:
    """One read of the page the agent works in: its URL and every requested condition, evaluated together.

    ``url`` None means the page could not be read (``error`` says why); every rule is then unknown.
    """

    url: str | None
    page: tuple | None  # identity of the page and of its current document
    generation: Any
    rules: Mapping[str, RuleValue]
    error: str | None = None


class PageProbes(Protocol):
    """What a state-polling trigger may ask about the current page. Conditions are addressed by name; the names
    and their definitions belong to the environment."""

    def names(self) -> tuple[frozenset[str], frozenset[str]]:
        """``(URL conditions, page-content conditions)`` this environment defines."""

    def url(self) -> str:
        """URL of the page the agent was last seen in."""

    def url_holds(self, name: str, url: str) -> bool | None:
        """Whether the URL part of condition ``name`` holds for ``url``; None when the condition has none."""

    def text_rule(self, text: Any) -> tuple[str, Any]:
        """``(name, rule)`` of a visible-text condition written in a task card."""

    async def read(self, rules: Mapping[str, Any]) -> PageRead:
        """Evaluate page-content conditions in one read. ``rules`` maps a name to None (a named condition of the
        environment) or to a rule returned by :meth:`text_rule`."""


@dataclass(frozen=True)
class CheckResult:
    """The verdict of one final-state check."""

    fn: str
    passed: bool | None
    error: str | None = None
    details: tuple[str, ...] = ()
    content: tuple[Mapping[str, Any], ...] = ()

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"fn": self.fn, "passed": self.passed, "error": self.error,
                               "details": list(self.details)}
        if self.content:
            out["content"] = list(self.content)
        return out


@dataclass(frozen=True)
class FinalState:
    """The final-state record of a trial; written as ``final_state.json``."""

    collected_t: float
    checks: Mapping[str, CheckResult] = field(default_factory=dict)
    state: Mapping[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        return {"version": 1, "collected_t": self.collected_t,
                "checks": {name: check.to_json() for name, check in self.checks.items()}, "state": dict(self.state)}


@dataclass(frozen=True)
class ResetInfo:
    """What :meth:`Environment.reset` reports; stored in the trial's ``meta.json``."""

    env_api: str | None = None  # interface version of the in-image environment service
    service_digest: str | None = None
    identity: Mapping[str, Any] = field(default_factory=dict)  # e.g. the start URL


@dataclass(frozen=True)
class Health:
    ok: bool = True
    detail: str | None = None


class Environment(Protocol):
    """One application world for one trial. Methods are called in this order: ``reset`` (before the trial
    clock starts), ``attach`` (the clock has started), any number of ``execute`` / ``sample_state`` / probes,
    ``detach``, ``collect_final_state``, ``close``."""

    async def reset(self, out_dir: str) -> ResetInfo:
        """Restore the seeded world, open the task's start state and take the baseline state sample. Files the
        environment produces go under ``out_dir``."""

    def tools(self) -> tuple[ToolSpec, ...]:
        """The tools offered to the agent."""

    def context(self) -> str:
        """One line telling the agent whom it works for and where that person is signed in."""

    async def observe(self) -> EnvObservation | None:
        """The current model-visible state."""

    async def execute(self, call: ToolCall, observer: ActionObserver) -> Execution:
        """Run one tool call under the action gate and return its result."""

    def gate(self) -> ActionGate: ...

    def attach(self, trace: TraceSink, clock: TrialClock) -> None:
        """Start writing state samples to the trace."""

    async def detach(self) -> None:
        """Stop periodic sampling; the trial has ended."""

    def tasks(self) -> Sequence[Any]:
        """The environment's background tasks; the trial ends without a result when one of them fails."""

    async def sample_state(self) -> StateSample:
        """Take one state sample now and write it, with the changes it found, to the trace."""

    def changes(self) -> Sequence[Mapping[str, Any]]:
        """The ``state_change`` events written so far."""

    def latest_sample(self) -> Mapping[str, Any]:
        """``{"t", "hash", "digest"}`` of the newest successful state sample."""

    def probes(self) -> PageProbes | None:
        """Page conditions for state-polling triggers; None when the environment has none."""

    def on_utterance_end(self, utt_id: str) -> None:
        """The user finished saying ``utt_id``."""

    async def health(self) -> Health: ...

    async def collect_final_state(self) -> FinalState:
        """Final samples and the live final-state checks. Called once, after ``detach``."""

    async def close(self) -> None: ...
