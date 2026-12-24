"""Contracts for local and process-isolated voice links."""
from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Protocol, TypeVar, runtime_checkable

from .agent import AgentSession, Observation, SessionConfig, SessionInfo, SessionRecord, ToolDelivery, ToolResult, Usage
from .environment import TrialClock

ClipT = TypeVar("ClipT", contravariant=True)


@dataclass(frozen=True)
class Activity:
    """A snapshot of the audio exchange, from which "the model is quiet" is derived."""

    playing: bool = False  # the player has an unfinished item
    response_active: bool = False  # between a response's start and its end
    response_requested: bool = False  # request_response() sent, the response has not started yet
    continuation_pending: bool = False  # tool results sent that no response has followed yet
    user_speaking: bool = False  # the agent stack hears the user
    output_pending: bool = False  # a finished response still has audio to emit
    calls_open: int = 0  # tool calls issued by the model and not yet answered
    input_pending: tuple[str, ...] = ()  # user utterances playing and not fully delivered
    last_playback_t: float | None = None


@dataclass(frozen=True)
class LinkEvent:
    t: float
    src: Mapping[str, Any] | None = field(default=None, kw_only=True)

    def trace(self) -> tuple[str, dict[str, Any]] | None:
        """``(kind, fields)`` of the trace event, or None when the event is not recorded."""
        return None


@dataclass(frozen=True)
class SpeechSpan:
    """One stretch of agent speech as playback saw it: the ``seq`` of its response, when it started and when
    it ended (or where it has got to)."""

    seq: int | None
    start_t: float
    end_t: float


@dataclass(frozen=True)
class At:
    """Play a clip with its first sample at ``start_t``; the utterance ends at ``end_t`` (default: the start
    plus the clip's duration)."""

    start_t: float
    end_t: float | None = None
    role: str = "opening"
    pause_after_s: float = 0.0
    # Queued speech only. The host owns this one-shot decision even for an isolated engine.
    before_start: Callable[[], Awaitable[bool]] | None = None


@dataclass(frozen=True)
class Receipt:
    utt_id: str
    start_t: float
    end_t: float
    queued: bool = True


@runtime_checkable
class VoiceLink(Protocol[ClipT]):
    """What the trial runner and the user simulator use of a link."""

    info: SessionInfo
    clock: TrialClock
    n_responses: int

    @property
    def seq(self) -> int: ...

    def latest_seq(self) -> int: ...

    def connection_seconds(self) -> float | None: ...

    def speech_spans(self) -> list[SpeechSpan]: ...

    def uncommitted_input(self) -> list[str]: ...

    def speech_owed(self, response_id: str | None) -> bool: ...

    def call_skipped(self) -> None: ...

    async def suppress(self, role: str) -> None: ...

    async def start(self, config: SessionConfig) -> SessionRecord:
        """Start the session; returns when it can take audio. Called before the trial clock starts."""

    def open(self, listener: Callable[[LinkEvent], None],
             on_tick: Callable[[float], None] | None = None) -> None:
        """The trial clock has started: begin sending audio, receiving events and playing. ``on_tick(now)``
        is called on every playback tick, after playback has advanced to ``now``."""

    async def play(self, clip: ClipT, schedule: At) -> Receipt:
        """Put a user clip on the audio the model hears."""

    def activity(self) -> Activity: ...

    async def tool_result(self, result: ToolResult, observation: Observation | None = None, *,
                          respond: bool = True) -> ToolDelivery:
        """Return a tool result to the model. ``respond=False`` sends it without making a continuation due."""

    async def barge(self, cause: str) -> None:
        """Interrupt the agent's speech now."""

    def hold(self) -> None:
        """Request no further response."""

    def conclude(self) -> None:
        """The trial's outcome is decided: request no further response; a session that cannot cancel a
        response is not listened to any more."""

    async def settle_response(self, wait_s: float, reason: str) -> None:
        """Cancel the response in progress and wait at most ``wait_s`` for its end (and its usage)."""

    async def freeze(self) -> None:
        """Stop sending, receiving and playing; the item that is playing ends here."""

    async def close(self) -> Usage:
        """Close the session and return its total usage."""


@runtime_checkable
class ClockSync(Protocol):
    """Optional link measurements for trial metadata."""

    @property
    def clock_sync(self) -> Mapping[str, float]: ...


@runtime_checkable
class VoiceRuntime(Protocol):
    """A suite may manage its own link and clip library for an attempt."""

    def voice_context(self, session_factory: Callable[[], AgentSession], item_id: str, directory: Path,
                      work: Path) -> AbstractAsyncContextManager[tuple[VoiceLink, Any]]: ...
