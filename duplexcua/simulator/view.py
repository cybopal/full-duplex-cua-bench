"""What the policies may read of a running trial."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence

from duplexcua.runner.events import Activity, AgentSpeech

INTERJECTION_ID = "e1"
ASK = "ask"


@dataclass(frozen=True)
class Delivery:
    """When an utterance was sent to the model in full: the time and ``seq`` of that ``audio_delivered``."""

    t: float
    seq: int


class TrialView(Protocol):
    """A read-only view of the trial. No policy reads the trace."""

    item_type: str

    def now(self) -> float:
        """Trial time, rounded to milliseconds."""

    def activity(self) -> Activity: ...

    def unheard(self) -> Sequence[str]:
        """The user's utterances, scheduled or playing, that the model has not received in full."""

    def delivery(self, utt_id: str) -> Delivery | None: ...

    def speech(self) -> Sequence[AgentSpeech]:
        """The agent's spoken items that have started playing, in the order they were reported."""

    def latest_seq(self) -> int:
        """``seq`` of the newest ``audio_delivered`` event."""

    def uncommitted_input(self) -> Sequence[str]:
        """The user's utterances the agent stack has detected but not yet put into the model's context."""

    def turns_since(self, response_id: str | None) -> Sequence[str]:
        """The user's utterances of turns that entered the model's context after ``response_id`` began."""

    def speech_owed(self, response_id: str | None) -> bool:
        """Whether the speech of ``response_id`` has not played to its end, or the speech of an earlier
        response has not been produced."""
