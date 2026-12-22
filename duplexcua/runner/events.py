"""Events and state a voice link reports to the trial runner.

Times are on the trial clock (seconds since the opening clip started, rounded to milliseconds). Every event
knows its trace form: :meth:`LinkEvent.trace` gives the Trace v1 kind and fields the runner writes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from duplexcua.api import Activity, LinkEvent, ModelError, ToolCall, Usage


@dataclass(frozen=True)
class AudioDelivered(LinkEvent):
    """Transport proof: user audio up to ``unit`` + 1 s has been sent. ``speech`` are the utterances voiced in
    the chunk just sent, ``completed`` those whose end it contained. ``seq`` numbers these events; responses,
    tool calls and speech carry the ``seq`` of the last one before their response began."""

    seq: int = 0
    unit: float = 0.0
    speech: tuple[str, ...] = ()
    completed: tuple[str, ...] = ()
    lag_s: float = 0.0

    def trace(self):
        return "audio_delivered", {"seq": self.seq, "unit": self.unit, "speech": list(self.speech),
                                   "lag_s": self.lag_s, "completed": list(self.completed)}


@dataclass(frozen=True)
class SpeechDetected(LinkEvent):
    """The agent stack detected the start or the end of user speech."""

    started: bool = True
    item_id: str | None = None
    audio_ms: int | None = None
    utt_ids: tuple[str, ...] = ()
    detect_delay_s: float | None = None
    server_item_id: str | None = None  # the protocol's own id, when ``item_id`` is the session's numbering

    def trace(self):
        server = {} if self.server_item_id is None else {"server_item_id": self.server_item_id}
        if self.started:
            return "vad_speech_started", {"audio_start_ms": self.audio_ms, "item_id": self.item_id,
                                          "utt_ids": list(self.utt_ids), "detect_delay_s": self.detect_delay_s,
                                          **server}
        return "vad_speech_stopped", {"audio_end_ms": self.audio_ms, "item_id": self.item_id, **server}


@dataclass(frozen=True)
class ResponseBegan(LinkEvent):
    """A response began. ``kind`` is ``model``, ``tools`` (a response that only carries tool calls) or ``voice``
    (a run of voiced audio in a continuous output stream)."""

    response_id: str = ""
    seq: int = 0
    requested: bool = False
    kind: str = "model"
    extra: Mapping[str, Any] = field(default_factory=dict)

    def trace(self):
        return "response_start", {"response_id": self.response_id, "seq": self.seq, "requested": self.requested,
                                  **self.extra}


@dataclass(frozen=True)
class ResponseEnded(LinkEvent):
    """A response ended. ``total_cost`` is the trial's cost so far. ``failure`` is set when the provider, not
    the model, failed: the trial has no result."""

    response_id: str = ""
    seq: int = 0
    status: str = "completed"
    details: Any = None
    usage: Usage | None = None
    total_cost: float | None = None
    n_tool_calls: int = 0
    latency_s: float = 0.0
    error: ModelError | None = None
    failure: BaseException | None = None
    kind: str = "model"
    extra: Mapping[str, Any] = field(default_factory=dict)

    def trace(self):
        cost = self.usage.cost if self.usage else None
        return "response_end", {**self.extra, 
            "response_id": self.response_id, "seq": self.seq, "status": self.status, "status_details": self.details,
            "usage": self.usage.raw if self.usage else None,
            "cost_usd": round(cost, 5) if cost is not None else None,
            "entry_cost_usd": round(self.total_cost, 4) if cost is not None and self.total_cost is not None else None,
            "n_tool_calls": self.n_tool_calls, "latency_s": self.latency_s}


@dataclass(frozen=True)
class PlaybackStarted(LinkEvent):
    item_id: str = ""
    response_id: str | None = None
    seq: int | None = None

    def trace(self):
        return "agent_audio_start", {"item_id": self.item_id, "response_id": self.response_id, "seq": self.seq}


@dataclass(frozen=True)
class PlaybackEnded(LinkEvent):
    """Playback of an item ended: ``finished``, ``interrupted`` (with its ``cause``) or ``episode_end``."""

    item_id: str = ""
    response_id: str | None = None
    seq: int | None = None
    reason: str = "finished"
    cause: str | None = None
    start_t: float | None = None
    played_ms: int = 0
    received_ms: int = 0
    end_t: float | None = None  # the trial time playback ended, when the event was reported later
    extra: Mapping[str, Any] = field(default_factory=dict)

    def trace(self):
        return "agent_audio_end", {"item_id": self.item_id, "response_id": self.response_id, "seq": self.seq,
                                   "reason": self.reason, "cause": self.cause, "start_t": self.start_t,
                                   "played_ms": self.played_ms, "received_ms": self.received_ms, **self.extra}


@dataclass(frozen=True)
class AgentSpeech(LinkEvent):
    """One spoken item of the agent with its transcript, reported once it is complete and has started playing.
    ``audio_start_t`` None: the item was dropped before it played and was never heard."""

    item_id: str = ""
    response_id: str | None = None
    seq: int | None = None
    text: str = ""
    status: str | None = None
    duration_s: float = 0.0
    audio_start_t: float | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    @property
    def played(self) -> bool:
        return self.audio_start_t is not None

    def trace(self):
        fields = {"seq": self.seq, "text": self.text, "duration_s": self.duration_s, "item_id": self.item_id,
                  "response_id": self.response_id, "status": self.status, **self.extra}
        if self.played:
            return "agent_speech", {**fields, "audio_start_t": self.audio_start_t}
        return "x.link.agent_speech_unplayed", fields


@dataclass(frozen=True)
class AgentSpeechPlayed(LinkEvent):
    """What was audibly played of a spoken turn, reported when its playback ended."""

    item_id: str = ""
    response_id: str | None = None
    seq: int | None = None
    played_text: str = ""
    played_ms: int = 0
    extra: Mapping[str, Any] = field(default_factory=dict)

    def trace(self):
        return "agent_speech_played", {"seq": self.seq, "response_id": self.response_id, "item_id": self.item_id,
                                       "played_text": self.played_text, "played_ms": self.played_ms, **self.extra}


@dataclass(frozen=True)
class ClipEvent(LinkEvent):
    """Playback stages for a user recording on the engine clock."""

    utt_id: str
    role: str
    stage: str
    extra: Mapping[str, Any] = field(default_factory=dict)

    def trace(self):
        if self.stage == "dropped":
            return "x.link.clip_dropped", {"utt_id": self.utt_id, "role": self.role}
        kind = "utterance_end" if self.stage in ("sent", "background_sent") else "utterance_start"
        return kind, {"utt_id": self.utt_id, "event_id": self.utt_id, "role": self.role,
                      "stage": self.stage, **self.extra}


@dataclass(frozen=True)
class ResponseIdle(LinkEvent):
    """The response finished playing with no tool result outstanding."""

    response_id: str = ""


@dataclass(frozen=True)
class VoiceAudio(LinkEvent):
    """Voiced output audio arrived on a continuous output stream. Not recorded."""


@dataclass(frozen=True)
class InputTranscribed(LinkEvent):
    """The agent stack transcribed user audio. ``committed``: with this transcript the turn entered the
    model's context."""

    item_id: str | None = None
    text: str = ""
    final: bool = True
    start_ms: int | None = None
    end_ms: int | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)
    committed: bool = False

    def trace(self):
        return "input_transcript", {"item_id": self.item_id, "text": self.text, "final": self.final,
                                    "start_ms": self.start_ms, "end_ms": self.end_ms, **self.extra}


@dataclass(frozen=True)
class InputReceived(LinkEvent):
    """A user turn entered the model's context as audio, without a transcript."""

    item_id: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    def trace(self):
        return "input_received", {"item_id": self.item_id, "start_ms": self.start_ms, "end_ms": self.end_ms,
                                  **self.extra}


@dataclass(frozen=True)
class ToolCallIssued(LinkEvent):
    """The model issued a tool call; the runner records it when it dispatches the call.

    ``dispatch`` False: the call is announced now and will be issued again, for execution, when its response
    has completed (or never, when it does not complete). ``announced`` True: this is that second issue.
    """

    call: ToolCall = None  # type: ignore[assignment]
    seq: int | None = None
    dispatch: bool = True
    announced: bool = False


@dataclass(frozen=True)
class ToolCallWithdrawn(LinkEvent):
    """The protocol withdrew a tool call it had issued: it is not executed, or its result is not returned."""

    call_id: str = ""


@dataclass(frozen=True)
class ProviderErrorSeen(LinkEvent):
    """The provider reported an error and the session goes on."""

    data: Mapping[str, Any] = field(default_factory=dict)
    error: ModelError | None = None  # the model's own outcome: the trial ends as ``error``

    def trace(self):
        return "error", {"source": "adapter", **self.data}


@dataclass(frozen=True)
class Diagnostic(LinkEvent):
    """A diagnostic fact of the link (``owner="link"``) or of the protocol; never read by scoring."""

    owner: str = "link"
    name: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)

    def trace(self):
        return f"x.{self.owner}.{self.name}", dict(self.data)


@dataclass(frozen=True)
class LinkFailed(LinkEvent):
    """The link cannot go on: the session failed or closed, or one of the link's own tasks raised."""

    error: BaseException = None  # type: ignore[assignment]
