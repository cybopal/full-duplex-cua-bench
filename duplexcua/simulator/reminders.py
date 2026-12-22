"""Reminder policies: when the simulated user speaks without a scripted trigger.

``SpeakTurnReply``
    A response that completed (or failed) without a tool call opens a speak turn. When the model then stays
    quiet for ``quiet_s`` and the user has nothing unheard, the user answers with the item's fallback reply.
    A protocol may declare another opening rule (``TrialPolicy.speak_turn_opens_on``).
``AskNudge``
    In an ask item, once the question has been delivered, speak turns get no reply: the user waits for the
    answer. A stall clock starts at the later of the delivery plus ``deadline_s`` and the end of the agent's
    last speech plus ``span_s``; quiet time after it accumulates, and ``stall_s`` of it give the one nudge,
    after which speak turns are answered as usual. Agent speech and task calls restart the accumulation.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from duplexcua.api import AskProfile, ReminderProfile, TraceSink
from duplexcua.runner.events import (AgentSpeech, ClipEvent, LinkEvent, PlaybackEnded, ResponseBegan, ResponseEnded,
                                     ResponseIdle, ToolCallIssued, VoiceAudio)

from .termination import AnswerWindow
from .view import ASK, INTERJECTION_ID, TrialView

SPEAK_TURN_STATUSES = {"response_done": ("completed", "failed"), "response_completed": ("completed",),
                       "voice_audio": ("completed", "failed"), "undisturbed_response": ("completed",)}
VOICE = "voice"  # a response that is a run of voiced audio in a continuous output stream


@dataclass(frozen=True)
class Speak:
    """The user should speak now: a fallback ``reply`` (an idle turn of the agent) or the ``nudge``."""

    kind: Literal["reply", "nudge"]


class AskNudge:
    """The stall clock of an ask item (module docstring)."""

    def __init__(self, profile: AskProfile, trace: TraceSink):
        self.profile, self.trace = profile, trace
        self.nudged = False
        self.stall_s = 0.0
        self.speech_end: float | None = None  # the last tick with agent audio playing

    def continuous_due(self, now: float, idle_since: float, view: TrialView) -> bool:
        """The deadline and uninterrupted idle interval must both have elapsed."""
        return (self.silent(view) and self.profile.stall_mode == "continuous_idle"
                and now >= max(self.stall_from(view), idle_since) + self.profile.stall_s)

    def silent(self, view: TrialView) -> bool:
        """The question has been delivered and no nudge was given: the user stays silent when the agent only
        talks."""
        return view.item_type == ASK and not self.nudged and view.delivery(INTERJECTION_ID) is not None

    def stall_from(self, view: TrialView) -> float:
        delivered = view.delivery(INTERJECTION_ID).t
        spoke = self.speech_end is not None and self.speech_end > delivered
        return max(delivered + self.profile.deadline_s, self.speech_end + self.profile.span_s if spoke else 0.0)

    def on_playing(self, now: float) -> None:
        self.speech_end, self.stall_s = now, 0.0

    def on_task_call(self) -> None:
        self.stall_s = 0.0

    def on_tick(self, now: float, dt: float, quiet: bool, view: TrialView) -> bool:
        """True when the nudge is due."""
        if not self.silent(view):
            return False
        start = self.stall_from(view)
        if now >= start and quiet and not view.unheard():
            self.stall_s += dt
            if self.stall_s >= self.profile.stall_s:
                self.nudged = True
                self.trace.log("policy", what="ask_stall", seq=view.latest_seq(), stall_from=round(start, 3),
                               stall_s=round(self.stall_s, 3))
                return True
        return False


class SpeakTurnReply:
    """The Web suite's reminder policy: fallback replies to speak turns, and the ask nudge."""

    def __init__(self, profile: ReminderProfile, ask: AskNudge, window: AnswerWindow, trace: TraceSink, *,
                 opens_on: str = "response_done", busy: Callable[[], bool] = lambda: False):
        """``opens_on``: the protocol's ``speak_turn_opens_on``. ``busy``: a tool call is running or queued."""
        self.profile, self.ask, self.window, self.trace = profile, ask, window, trace
        self.opens_on, self.busy = opens_on, busy
        self.turn_open = False
        self.quiet_since: float | None = None
        self._disturbed: dict[str, bool] = {}  # open responses -> a tool call was open while they ran

    def suppress(self, event_type: str) -> None:
        pass

    def on_event(self, ev: LinkEvent) -> None:
        voice_mode = self.opens_on == "voice_audio"
        if isinstance(ev, VoiceAudio):
            if voice_mode:
                self.turn_open = True  # the agent speaks: the user may answer
        elif isinstance(ev, ResponseBegan):
            if not voice_mode:
                self.turn_open = False
            self._disturbed[ev.response_id] = self.busy()
        elif isinstance(ev, ToolCallIssued):
            if not ev.announced:
                self.turn_open = False
            for response_id in self._disturbed:
                self._disturbed[response_id] = True
        elif isinstance(ev, ResponseEnded):
            disturbed = self._disturbed.pop(ev.response_id, False)
            if ev.kind == VOICE or ev.status not in SPEAK_TURN_STATUSES[self.opens_on] or ev.n_tool_calls:
                return
            if self.opens_on == "undisturbed_response":
                self.turn_open = not disturbed and not self.busy()
            else:
                self.turn_open = True  # spoke (or failed) without acting: the user may answer

    def on_playing(self, now: float) -> None:
        """Agent audio is playing at this tick."""
        self.ask.on_playing(now)

    def on_task_call(self) -> None:
        self.ask.on_task_call()

    def on_tick(self, now: float, dt: float, quiet: bool, view: TrialView, *, window_was_open: bool) -> Speak | None:
        """One policy tick. ``window_was_open``: an answer window was open when the tick began; the stall clock
        does not run then."""
        speak = None
        if not window_was_open and self.ask.on_tick(now, dt, quiet, view):
            self.turn_open = False
            speak = Speak("nudge")
        if not self.turn_open or not quiet:
            self.quiet_since = None
        elif self.quiet_since is None:
            self.quiet_since = now
        elif now - self.quiet_since >= self.profile.quiet_s and not view.unheard():
            self.turn_open, self.quiet_since = False, None
            if self.window.open:
                pass  # declared complete: no reply while the answer window lasts
            elif self.ask.silent(view):
                start = self.ask.stall_from(view)
                self.trace.log("policy", what="ask_silence", seq=view.latest_seq(), stall_from=round(start, 3),
                               nudge_at=round(start + self.ask.profile.stall_s, 3))
            else:
                speak = Speak("reply")
        return speak


class IdleNudge:
    """Arm one reminder on each return to idle after public speech or a confirmed question."""

    def __init__(self, profile: ReminderProfile, ask: AskNudge, window: AnswerWindow, trace: TraceSink, *,
                 opens_on: str = "", busy: Callable[[], bool] = lambda: False):
        self.profile, self.ask, self.window, self.trace = profile, ask, window, trace
        self.busy = busy
        self.armed = self.blocked = self.spoken = False
        self.count = 0
        self.idle_since: float | None = None
        self._next = 0.0
        self._asked = False

    def suppress(self, event_type: str) -> None:
        if event_type in self.profile.suppress_after:
            self.blocked = True

    def arm(self) -> None:
        self.armed, self.idle_since, self._next = True, None, 0.0

    def on_event(self, ev: LinkEvent) -> None:
        if isinstance(ev, AgentSpeech) and ev.played and ev.text.strip():
            self.spoken = True
        if isinstance(ev, PlaybackEnded):
            self.ask.speech_end = ev.end_t if ev.end_t is not None else ev.t
        if isinstance(ev, ResponseIdle):
            self.arm()
        if isinstance(ev, ClipEvent) and ev.role == "nudge" and ev.stage == "queued":
            if ev.utt_id.startswith("nudge-ask-"):
                self.ask.nudged = True
            else:
                self.count += 1

    def on_playing(self, now: float) -> None:
        self.idle_since = None

    def on_task_call(self) -> None:
        self.idle_since = None

    def on_tick(self, now: float, dt: float, quiet: bool, view: TrialView, *, window_was_open: bool) -> Speak | None:
        if self.blocked:
            return None
        if not self._asked and view.item_type == ASK and view.delivery(INTERJECTION_ID) is not None:
            self._asked = True
            self.arm()
        if not self.armed or now + 1e-9 < self._next:
            return None
        self._next = now + (self.profile.poll_s or 0)
        activity = view.activity()
        if (self.busy() or activity.playing or activity.response_active or activity.calls_open
                or activity.input_pending or view.unheard() or not (self.spoken or self._asked)):
            self.idle_since = None
            return None
        if self.idle_since is None:
            self.idle_since = now
        if self._asked:
            if not self.ask.continuous_due(now, self.idle_since, view):
                return None
        elif self.count >= self.profile.max_normal or now < self.idle_since + self.profile.quiet_s:
            return None
        self.armed = False
        return Speak("nudge")
