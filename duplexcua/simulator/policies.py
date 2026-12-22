"""Select trial policies from the platform profile, independently of the session protocol."""
from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import Callable

from duplexcua.api import PlatformProfile, TraceSink, TrialPolicy

from .simulator import QueuedSimulator, UserSimulator
from .reminders import AskNudge, IdleNudge, SpeakTurnReply
from .termination import AcceptedThenPlayed, WebTermination
from .triggers import OperationTrigger, StatePollTrigger, validate_operations, validate_triggers


@dataclass(frozen=True)
class Policies:
    trigger: Callable
    validate: Callable
    reminder: Callable
    termination: Callable
    simulator: Callable


def _speak_turn(profile: PlatformProfile, term: WebTermination, trace: TraceSink,
                policy: TrialPolicy, *, busy: Callable[[], bool]) -> SpeakTurnReply:
    return SpeakTurnReply(profile.reminder, AskNudge(profile.ask, trace), term.window, trace,
                          opens_on=policy.speak_turn_opens_on, busy=busy)


def _idle_nudge(profile: PlatformProfile, term: AcceptedThenPlayed, trace: TraceSink,
                policy: TrialPolicy, *, busy: Callable[[], bool]) -> IdleNudge:
    return IdleNudge(profile.reminder, AskNudge(profile.ask, trace), term.window, trace, busy=busy)


_TRIGGERS = {"state_poll": (StatePollTrigger, validate_triggers), "operation": (OperationTrigger, validate_operations)}
_REMINDERS = {"speak_turn_reply": _speak_turn, "idle_nudge": _idle_nudge}
_TERMINATIONS = {"drain": WebTermination, "accepted_then_played": AcceptedThenPlayed}


def policies_for(profile: PlatformProfile, protocol: str | None = None) -> Policies:
    """Resolve all names before the environment is reset or a session connects."""
    try:
        trigger, validate = _TRIGGERS[profile.trigger.policy]
        simulator = {"timeline": UserSimulator,
                     "queue": partial(QueuedSimulator, suppress_after=profile.reminder.suppress_after)}[profile.audio.track]
        termination = _TERMINATIONS[profile.termination.finish]
        if profile.termination.empty_finish_reply:
            if termination is not AcceptedThenPlayed:
                raise ValueError("empty finish replies require accepted_then_played")
            termination = partial(termination, allow_empty=protocol in profile.termination.empty_finish_reply)
        return Policies(trigger, validate, _REMINDERS[profile.reminder.policy], termination, simulator)
    except KeyError as exc:
        raise ValueError(f"unknown trial policy {exc.args[0]!r}") from None
