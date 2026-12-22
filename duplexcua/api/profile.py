"""The platform profile: every constant of the trial protocol that a platform fixes.

The runner, the simulator and the policies contain no numbers of their own; they read them here. A suite
provides one profile (for the Web suite: :data:`duplexcua.envs.web.profile.WEB_PROFILE`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from .agent import ObservationPolicy


@dataclass(frozen=True)
class AudioProfile:
    """``chunk_s``: audio the pump takes per step (None: one session frame). ``delivered_every_s``: longest
    time between two ``audio_delivered`` events. ``tick_s``: period of the trial's tick: simulated playback
    advances, then the reminder and termination rules run. For queued playback, ``transcript_rules``
    selects an input clock per protocol. A delta run uses stream time, an anchored span uses session
    time, and a lagged span uses the sent sample count corrected for recognition latency."""

    chunk_s: float | None = None
    delivered_every_s: float = 1.0
    tick_s: float = 0.01
    barge_mode: Literal["vad", "vad+track"] = "vad"
    response_gate: str = "idle"
    response_gates: tuple[tuple[str, str], ...] = field(default=(), metadata={"omit_default": True})
    transcript_rules: tuple[tuple[str, str], ...] = field(default=(), metadata={"omit_default": True})
    barge_actions: tuple[tuple[str, str], ...] = field(default=(), metadata={"omit_default": True})
    provider_errors: Literal["session", "retry"] = field(default="session", metadata={"omit_default": True})
    track: Literal["timeline", "queue"] = field(default="timeline", metadata={"omit_default": True})
    pacing: Literal["absolute", "relative"] = field(default="absolute", metadata={"omit_default": True})
    resampler: Literal["sinc96", "ratecv"] = field(default="sinc96", metadata={"omit_default": True})
    delivery_rule: Literal["sent", "vad_confirmed"] = field(default="sent", metadata={"omit_default": True})
    player: Literal["session", "elapsed"] = field(default="session", metadata={"omit_default": True})
    keep_audio: bool = field(default=False, metadata={"omit_default": True})
    guard_after_background_s: float = field(default=0.0, metadata={"omit_default": True})


@dataclass(frozen=True)
class SimulatorProfile:
    """``reply_delay_s``: the user's reaction time before a fallback reply. ``available_after_end_s``: an
    utterance counts as available this long after it ends."""

    reply_delay_s: float = 1.0
    available_after_end_s: float = 0.6


@dataclass(frozen=True)
class TriggerProfile:
    """``poll_s``: period of the state poll. ``gate_wait_s``: how long a confirmation waits for an agent action
    in flight to end before it is retried. ``sample_wait_s``: longest wait for a forced state sample."""

    poll_s: float = 0.2
    gate_wait_s: float = 2.0
    sample_wait_s: float = 3.0
    policy: str = field(default="state_poll", metadata={"omit_default": True})


@dataclass(frozen=True)
class ReminderProfile:
    """``quiet_s``: quiet time after a speak turn before the user answers it. The reminder rules are evaluated
    on every playback tick (``audio.tick_s``)."""

    quiet_s: float = 3.0
    policy: str = field(default="speak_turn_reply", metadata={"omit_default": True})
    poll_s: float | None = field(default=None, metadata={"omit_default": True})
    max_normal: int = field(default=2, metadata={"omit_default": True})
    suppress_after: tuple[str, ...] = field(default=(), metadata={"omit_default": True})


@dataclass(frozen=True)
class AskProfile:
    """Items in which the user asks a question. ``deadline_s``: time the agent has to start answering once the
    question was delivered. ``span_s``: time granted after the agent's last speech. ``stall_s``: quiet time
    after which the user nudges, once. ``answer_window``: a completion declared while an answer may still come
    does not end the trial at once."""

    deadline_s: float = 30.0
    span_s: float = 20.0
    stall_s: float = 20.0
    answer_window: bool = True
    stall_mode: Literal["accumulated_quiet", "continuous_idle"] = field(default="accumulated_quiet", metadata={"omit_default": True})


@dataclass(frozen=True)
class TerminationProfile:
    """``finish_drain_s``: longest wait for the agent's audio to end after it declared completion.
    ``max_idle_turns``: speak turns in a row, each answered by the user, that end the trial as ``idle``.
    ``max_repeated_errors`` / ``max_same_errors``: the same failing tool call in a row / in the trial that end
    it as ``stuck``. ``max_no_progress``: identical successful actions in a row that leave the page unchanged
    and end it as ``no_progress``; ``wait_actions`` reset the count. ``max_failed_responses``: failed responses
    in a row that end it as ``error``. ``timeout_s``: default deadline of an item. ``cancel_wait_s``: longest
    wait for the usage of a response cancelled at the end. ``live_during_cancel_wait``: during that wait the
    trial keeps running (audio is sent, queued tool calls execute, reminders may fire)."""

    finish_drain_s: float = 10.0
    drain_poll_s: float = 0.05
    grace_poll_s: float = 0.01  # poll period while waiting out a completion's grace time
    max_idle_turns: int = 3
    max_repeated_errors: int = 5
    max_same_errors: int = 8
    max_no_progress: int = 12
    wait_actions: frozenset[str] = frozenset({"wait", "browser_wait_for"})
    max_failed_responses: int = 3
    timeout_s: float = 180.0
    cancel_wait_s: float = 3.0
    live_during_cancel_wait: bool = True
    watchdog_poll_s: float = 0.05
    # Retry request failures separately from the episode deadline. Legacy profiles retain
    # their original timeout and connection-error classification.
    retry_request_errors: bool = field(default=False, metadata={"omit_default": True})
    preserve_after_cleanup_error: bool = field(default=False, metadata={"omit_default": True})
    finish: str = field(default="drain", metadata={"omit_default": True})
    # A completed reply with no audio can acknowledge an accepted finish on these protocols.
    empty_finish_reply: tuple[str, ...] = field(default=(), metadata={"omit_default": True})


@dataclass(frozen=True)
class BudgetProfile:
    """Caps on what trials consume. ``trial_cap_usd`` is part of the trial rules: a session that reports its
    cost ends as ``budget``, a scored outcome, when one trial costs more. ``run_cap_usd`` and
    ``run_cap_conn_s`` (seconds of connection time) are limits over all trials of a run directory: the trial that
    reaches one ends without a result and the run stops. They are set per run and are None, no limit, otherwise."""

    trial_cap_usd: float | None = 1.5
    run_cap_usd: float | None = None
    run_cap_conn_s: float | None = None


@dataclass(frozen=True)
class PlatformProfile:
    suite: str
    prompts: str  # data package holding the prompt files
    initial_observation: bool = True  # the model is given the start state before the clock starts
    observations: ObservationPolicy = field(default_factory=ObservationPolicy)
    audio: AudioProfile = field(default_factory=AudioProfile)
    simulator: SimulatorProfile = field(default_factory=SimulatorProfile)
    trigger: TriggerProfile = field(default_factory=TriggerProfile)
    reminder: ReminderProfile = field(default_factory=ReminderProfile)
    ask: AskProfile = field(default_factory=AskProfile)
    termination: TerminationProfile = field(default_factory=TerminationProfile)
    budget: BudgetProfile = field(default_factory=BudgetProfile)
    staged_tools: bool = field(default=False, metadata={"omit_default": True})
    tool_records: str | None = field(default=None, metadata={"omit_default": True})

    def recording_name(self) -> str:
        """An explicit name overrides the original default. Reject contradictory settings."""
        if self.staged_tools and self.tool_records not in (None, "staged"):
            raise ValueError("inconsistent tool recording settings")
        return self.tool_records if self.tool_records is not None else ("staged" if self.staged_tools else "direct")
