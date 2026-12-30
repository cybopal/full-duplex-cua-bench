"""The agent session: what a system under test implements to be evaluated.

An :class:`AgentSession` speaks one protocol. It connects, configures the model, takes user audio frame by
frame, yields normalised :class:`AgentEvent` objects, returns tool results and closes. It holds no clock policy,
no playback simulation, no reminder or termination rule and executes no tool: those belong to the benchmark
(``duplexcua.runner``), which is the same for every session.

The smallest useful implementation subclasses :class:`duplexcua.agents.base.BaseSession`, declares a
:class:`SessionInfo` with ``continuation="auto"``, ``interruption="local"`` and ``observation_edit="none"``, and
implements ``start``, ``send_audio``, ``events``, ``tool_result`` and ``close``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Literal, Mapping, Protocol, Sequence, runtime_checkable

# --------------------------------------------------------------------------------------------- data types


@dataclass(frozen=True)
class AudioFormat:
    """PCM16 mono little-endian audio as the session wants it."""

    sample_rate: int
    frame_ms: int  # send_audio() takes exactly this much per call
    min_gap_ms: int = 0  # shortest time between two sends, also when the sender is late


@dataclass(frozen=True)
class ToolSpec:
    """One tool offered to the model. ``parameters`` is a JSON Schema; adapters convert it to their wire form."""

    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True)
class ToolCall:
    """A tool call issued by the model.

    ``arguments`` is the raw JSON text as the model produced it; the benchmark parses it. ``malformed`` is set,
    instead of raising, when the call's id, name or arguments are unusable.
    """

    call_id: str
    name: str
    arguments: str
    response_id: str | None = None
    item_id: str | None = None  # protocol item id of the call, when the protocol has one
    batch_id: str | None = None  # calls the protocol delivered together
    malformed: str | None = None
    answerable: bool = True  # False: a malformed call that cannot be answered (no usable id or name)


@dataclass(frozen=True)
class ContentBlock:
    """A piece of model-visible content. Observations are text; there is no other type in this version."""

    type: Literal["text"]
    text: str


def text_block(text: str) -> ContentBlock:
    return ContentBlock("text", text)


def text_of(content: Sequence[ContentBlock]) -> str:
    """The text of a content sequence, concatenated."""
    return "".join(block.text for block in content)


@dataclass(frozen=True)
class ToolResult:
    """The result of one tool call, as the model should see it."""

    call_id: str
    content: tuple[ContentBlock, ...]
    is_error: bool = False


@dataclass(frozen=True)
class Observation:
    """The state of the environment as given to the model.

    ``obs_id`` is assigned by the benchmark; the trace's ``observation`` event carries the same id. Observations
    with the same ``identity`` are pages of one screen.
    """

    obs_id: str
    content: tuple[ContentBlock, ...]
    identity: str | None = None


@dataclass(frozen=True)
class ObservationPolicy:
    """How older observations are shortened in the model's context, for sessions that can edit it.

    A tool result whose text contains ``marker`` carries an observation: everything from the marker on. Only the
    newest ``keep`` observations stay in full; in an older result the observation is replaced by ``folded_text``.
    """

    keep: int = 1
    folded_text: str = "[snapshot of an earlier turn omitted]"
    marker: str = "### Snapshot"
    drop_initial: bool = True  # remove the start observation once a newer one exists
    shape: Literal["refold_in_place", "summary_then_delete"] = "refold_in_place"


@dataclass(frozen=True)
class SessionConfig:
    """Everything a session needs to start one trial."""

    instructions: str
    tools: tuple[ToolSpec, ...]
    initial_observation: Observation | None  # None: the model must observe through a tool
    observations: ObservationPolicy = field(default_factory=ObservationPolicy)
    language: str = "en"
    options: Mapping[str, Any] = field(default_factory=dict)  # protocol options from the model profile


@dataclass(frozen=True)
class TrialPolicy:
    """How the benchmark's trial rules apply to one protocol.

    The defaults are the reference behaviour. Every other value keeps what the evaluation of a protocol has
    always done, so that results stay comparable; a session declares it in :attr:`SessionInfo.policy`.

    ``cancel_at_end``
        When the trial's outcome is decided while a response is in progress, the benchmark calls
        :meth:`AgentSession.cancel_response` and waits for the response's end (and its usage). False for
        protocols that cannot cancel: the trial stops at once.
    ``connection_budget``
        What the service bills, or limits, is the time a connection is open. Every run counts connection time;
        for these protocols it is the number to watch and to limit.
    ``screenshots``
        ``file``: the environment stores a screenshot after every action. ``hash_only``: it keeps only the
        image's digest (for the no-progress rule), so no pixels of the application are written.
    ``malformed_call_limit`` / ``malformed_call_reply``
        A malformed tool call (:attr:`ToolCall.malformed`) is answered with ``malformed_call_reply`` (None: the
        benchmark's standard text) and counted; this many in a row end the trial as ``error``. A malformed call
        that is not :attr:`ToolCall.answerable` ends it at once.
    ``speak_turn_opens_on``
        When the agent's turn counts as "spoke without acting", so that the user may answer it.
        ``response_done``: a response without tool calls completed or failed. ``response_completed``: a response
        without tool calls completed. ``voice_audio``: any voiced output audio, and a response without tool
        calls that completed or failed. ``undisturbed_response``: a response completed while no tool call was
        open at its start, during it or at its end.
    ``idle_reset_at``
        A task call ends a run of idle turns when it is issued (``arrival``) or when it is executed
        (``execution``).
    ``finish_reply`` / ``finish_skip_reply`` / ``finish_grace_s`` / ``finish_drain``
        An accepted completion is answered with ``finish_reply`` (None: it is not answered), the remaining calls
        of its batch with ``finish_skip_reply`` without being executed; the trial then waits ``finish_grace_s``
        from the completion call and lets the agent's audio end: for the profile's drain time (``bounded``),
        without a bound (``unbounded``) or not at all (``none``).
    ``ask_window_speech_end``
        How the answer window of an ask item estimates the end of the agent's speech: the time its transcript
        was reported plus its duration (``reported_plus_duration``), the end of its playback so far
        (``playback``), or its playback start plus the longer of its duration and the time played
        (``playback_projected``).
    ``finish_speech_wait_s`` / ``finish_input_rule``
        Before a completion is judged the trial waits, at most ``finish_speech_wait_s``, until the speech of the
        declaring response has been played and the speech of every earlier response has been produced (for
        protocols whose speech is synthesised after the response ended). ``finish_input_rule`` says which user
        speech holds a completion back: speech not yet sent in full (``delivered``), or also speech the agent
        stack has detected but not yet put into the model's context, and a turn that entered the context after
        the declaring response began; the latter rule is applied again after the agent's audio has ended
        (``committed``).
    ``late_failure_overrides_outcome``
        A provider failure seen after the outcome was decided still invalidates the trial.
    ``barge_cut``
        False: playback is not cut when the agent stack reports user speech.
    ``gate_poll``
        The response gate is re-evaluated on every playback tick, not only on events.
    ``quiet_after_tool_result``
        For a protocol that continues by itself: the time between a tool result and the model's next event
        counts as quiet (no continuation is considered pending).
    ``connection_budget_check``
        When the run's limit on connection time is checked: at every response end and usage report, or on every policy tick.
    ``rate_limit_stops_run``
        A trial that the provider's rate limit left without a result is recorded as a failed attempt and the
        run stops there, instead of the trial being repeated at once.
    ``record_after_outcome``
        For a protocol that cannot cancel (``cancel_at_end`` False): response ends and provider errors that
        arrive between the decision of the outcome and the end of the trial are still recorded. Nothing acts
        on them, except that a provider failure among them counts as a late failure.
    ``queued_barge`` / ``queued_response_gate`` / ``empty_finish_reply``
        Read only on a platform that queues the user's speech (``AudioProfile.track="queue"``).
        ``queued_barge`` is what a barge-in does besides stopping playback: ``session`` follows
        ``SessionInfo.interruption``, ``local`` sends nothing, ``cancel`` calls
        :meth:`AgentSession.cancel_response`. ``queued_response_gate`` names the response gate to use in place
        of the platform's. ``empty_finish_reply``: a completed reply without audio may acknowledge an accepted
        completion.
    """

    cancel_at_end: bool = True
    connection_budget: bool = False
    screenshots: Literal["file", "hash_only"] = "file"
    malformed_call_limit: int = 3
    malformed_call_reply: str | None = None
    speak_turn_opens_on: Literal["response_done", "response_completed", "voice_audio",
                                 "undisturbed_response"] = "response_done"
    idle_reset_at: Literal["arrival", "execution"] = "arrival"
    finish_reply: str | None = None
    finish_skip_reply: str | None = None
    finish_grace_s: float = 0.0
    finish_drain: Literal["bounded", "unbounded", "none"] = "bounded"
    finish_speech_wait_s: float = 0.0
    finish_input_rule: Literal["delivered", "committed"] = "delivered"
    ask_window_speech_end: Literal["reported_plus_duration", "playback", "playback_projected"] = \
        "reported_plus_duration"
    late_failure_overrides_outcome: bool = False
    barge_cut: bool = True
    gate_poll: bool = False
    quiet_after_tool_result: bool = False
    connection_budget_check: Literal["response_done", "tick"] = "response_done"
    record_after_outcome: bool = False
    rate_limit_stops_run: bool = False
    queued_barge: Literal["session", "local", "cancel"] = "session"
    queued_response_gate: str | None = None
    empty_finish_reply: bool = False


@dataclass(frozen=True)
class SessionInfo:
    """Static facts about a protocol, available before ``start()``. The benchmark adapts to them.

    ``turn_detection``
        Who produces :class:`SpeechStarted` / :class:`SpeechStopped`: the server's voice activity detection, the
        client (the session runs its own), or the input transcript.
    ``interruption``
        What happens to the model's speech when the user barges in. ``truncate``: the benchmark stops playback
        and calls :meth:`AgentSession.interrupt` so the session can cut the model's context to what was heard.
        ``local``: playback stops, the session is not asked to do anything. ``server``: the server cut the
        response itself and says so with :class:`OutputInterrupted`. ``internal``: the session decides inside
        ``send_audio`` and uses the playback probe.
    ``continuation``
        ``explicit``: after tool results the benchmark must call :meth:`AgentSession.request_response`.
        ``auto``: the model continues by itself.
    ``output_items`` / ``output_end``
        How output audio is delimited: items announced by the server and closed by :class:`AudioEnd`
        (``server`` / ``item_done``), several such items per spoken reply (``chunks``; ``AudioOut.speech_id``
        names the reply), one item per response, or one continuous stream.
    ``speech_text``
        ``with_item``: the transcript of an audio item arrives with it. ``at_end``: transcripts are attributed
        after playback.
    ``input_timing``
        For ``turn_detection="transcript"``: the clock of the positions in :class:`InputTranscript`, from which
        a platform that needs proof of delivery matches a transcript to the user's speech. ``stream``:
        ``start_ms`` / ``end_ms`` are positions in the input stream. ``session``: they count from the
        ``session_updated`` :class:`ClockAnchor`. ``sent``: the events carry no positions; a turn spans the
        audio sent between its first partial and its final transcript, less the recognition lag.
    ``observation_edit``
        ``fold``: the session can shorten older observations in the model's context
        (:class:`ObservationPolicy`). ``none``: it cannot.
    """

    protocol: str  # registry key, e.g. "openai_realtime"
    audio_in: AudioFormat
    audio_out_rate: int
    turn_detection: Literal["server", "client", "transcript"] = "server"
    interruption: Literal["truncate", "local", "server", "internal"] = "local"
    continuation: Literal["explicit", "auto"] = "auto"
    output_items: Literal["server", "chunks", "per_response", "stream"] = "server"
    output_end: Literal["item_done", "response_done", "exhaustion"] = "item_done"
    speech_text: Literal["with_item", "at_end"] = "with_item"
    input_timing: Literal["stream", "session", "sent"] | None = None
    observation_edit: Literal["fold", "none"] = "none"
    initial_observation_channel: Literal["item", "instructions", "none"] = "item"
    usage_unit: Literal["tokens_usd", "tokens", "seconds", "connection_seconds", "none"] = "none"
    hears_background: bool = True  # the model receives the audio itself, so background speech reaches it
    policy: TrialPolicy = field(default_factory=TrialPolicy)


@dataclass(frozen=True)
class Usage:
    """What a response, or a whole session, consumed. Keys of ``tokens`` and ``seconds`` are adapter-defined."""

    tokens: Mapping[str, int] = field(default_factory=dict)
    seconds: Mapping[str, float] = field(default_factory=dict)
    cost: float | None = None
    currency: str | None = None
    complete: bool = True
    raw: Any = None  # the provider's own usage object


@dataclass(frozen=True)
class SessionRecord:
    """What ``start()`` reports about the configured session; stored in the trial's ``meta.json``."""

    model: str
    voice: str | None
    endpoint: str  # without credentials
    session_echo: Mapping[str, Any] = field(default_factory=dict)  # the session as the server confirmed it
    tools: tuple[str, ...] = ()
    notes: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HeardAudio:
    """How much of one unfinished output item the user actually heard."""

    item_id: str
    response_id: str | None
    played_ms: int
    started: bool  # False: never played, fully unheard


ToolDelivery = Literal["sent", "acknowledged", "superseded", "held", "withdrawn"]
PlaybackProbe = Callable[[], Sequence[HeardAudio]]

# --------------------------------------------------------------------------------------------- events


@dataclass(frozen=True)
class AgentEvent:
    """Base of everything a session yields. ``t`` is the arrival time on ``time.monotonic()`` of the process the
    session runs in; the benchmark converts it to trial time."""

    t: float


@dataclass(frozen=True)
class SpeechStarted(AgentEvent):
    """The agent stack detected the start of user speech. ``audio_ms`` is the position in the input stream;
    when the protocol does not give one, ``lag_s`` says how long after the speech the event typically comes
    and the benchmark estimates the position. ``server_item_id`` is the protocol's own id of the segment when
    the session numbers the segments itself (a protocol may reuse its ids)."""

    item_id: str | None = None
    audio_ms: int | None = None
    lag_s: float | None = None
    server_item_id: str | None = None


@dataclass(frozen=True)
class SpeechStopped(AgentEvent):
    """The agent stack detected the end of user speech. ``commit_pending`` means the user turn is not in the
    model's context yet; the matching ``InputTranscript(committed=True)`` clears it."""

    item_id: str | None = None
    audio_ms: int | None = None
    commit_pending: bool = False
    lag_s: float | None = None
    server_item_id: str | None = None


@dataclass(frozen=True)
class InputTranscript(AgentEvent):
    """A transcript of user audio produced by the agent stack."""

    item_id: str | None = None
    text: str = ""
    final: bool = True
    start_ms: int | None = None
    end_ms: int | None = None
    committed: bool = False
    extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class InputCommitted(AgentEvent):
    """A user turn entered the model's context without a transcript (the model was given the audio). Clears
    ``SpeechStopped.commit_pending`` like ``InputTranscript(committed=True)``."""

    item_id: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ResponseStarted(AgentEvent):
    """A response began. Every response gets a ``ResponseStarted`` / ``ResponseDone`` pair, with a synthetic id
    when the protocol has none. ``requested`` says whether it answers ``request_response()``; None lets the
    benchmark infer it."""

    response_id: str = ""
    requested: bool | None = None
    kind: Literal["model", "voice", "tools"] = "model"
    announcement_id: str | None = None  # the ResponseAnnounced this response fulfils


@dataclass(frozen=True)
class ResponseAnnounced(AgentEvent):
    """The server announced a response that has not started yet (for example a delegation to a planner). Until
    a ``ResponseStarted`` with the same ``announcement_id`` the model does not count as quiet."""

    announcement_id: str = ""


@dataclass(frozen=True)
class AudioOut(AgentEvent):
    """Output audio: PCM16 mono at ``sample_rate``. ``item_id`` groups the audio of one spoken item.

    When a spoken reply arrives as several audio items (``output_items="chunks"``), ``speech_id`` names the
    reply and ``text`` is the text this item speaks; an event with text and no audio adds text that has no
    sound of its own."""

    response_id: str | None = None
    item_id: str | None = None
    pcm: bytes = b""
    sample_rate: int = 24000
    stream_ms: int | None = None
    text: str | None = None
    speech_id: str | None = None


@dataclass(frozen=True)
class AudioEnd(AgentEvent):
    """No more audio will arrive for ``item_id``. ``final_for_response`` clears ``ResponseDone.speech_pending``."""

    response_id: str | None = None
    item_id: str | None = None
    final_for_response: bool = False


@dataclass(frozen=True)
class OutputTranscript(AgentEvent):
    """The transcript of the model's speech. ``final`` marks the complete text of ``item_id``; ``status`` is the
    protocol's status of that item, when it has one."""

    response_id: str | None = None
    item_id: str | None = None
    text: str = ""
    final: bool = True
    status: str | None = None
    start_ms: int | None = None
    end_ms: int | None = None


@dataclass(frozen=True)
class ToolCallEvent(AgentEvent):
    """The model issued a tool call. A malformed call is reported here too (``ToolCall.malformed``).

    ``dispatch`` False announces a call that is not to be executed yet: the session issues it again, with
    ``dispatch`` True, once it may run (for example when its response has completed), or never."""

    call: ToolCall = None  # type: ignore[assignment]
    dispatch: bool = True


@dataclass(frozen=True)
class ToolCallCancelled(AgentEvent):
    """The protocol withdrew a call it had issued."""

    call_id: str = ""


@dataclass(frozen=True)
class ToolResultAcknowledged(AgentEvent):
    """The server confirmed that a tool result is in the model's context. Only protocols that may reject a
    result need to say so (see :meth:`AgentSession.accepts_response_request`)."""

    call_id: str = ""


@dataclass(frozen=True)
class ModelError:
    """The model's own outcome: it is scored, never retried."""

    kind: Literal["refusal", "content", "context_length", "failed_response", "malformed_call"]
    message: str
    code: str | None = None


@dataclass(frozen=True)
class ResponseDone(AgentEvent):
    """A response ended.

    ``output_items`` are the ids of its output items: their audio is complete. ``speech_pending`` means that not
    all audio of the response has been emitted yet. ``error`` is set when the response failed for a reason that
    is the model's own. ``failure`` is set when it failed for a reason that is the provider's: the benchmark
    records the response and ends the trial without a result.
    """

    response_id: str = ""
    status: Literal["completed", "cancelled", "failed", "incomplete"] | str = "completed"
    usage: Usage | None = None
    output_items: tuple[str, ...] = ()
    speech_pending: bool = False
    error: ModelError | None = None
    failure: "SessionError | None" = None
    details: Any = None  # the provider's status details, without credentials
    interrupted_if_buffered: bool = False  # the protocol does not say whether the server cut this response:
    # it did if audio of the response is still unplayed (the benchmark then records it as cancelled)
    extra: Mapping[str, Any] = field(default_factory=dict)  # further facts recorded with the response's end


@dataclass(frozen=True)
class OutputInterrupted(AgentEvent):
    """The server already cut the response because the user spoke."""

    response_id: str | None = None
    source: Literal["server", "inferred"] = "server"


@dataclass(frozen=True)
class UsageUpdate(AgentEvent):
    """Usage that belongs to no single response."""

    usage: Usage = field(default_factory=Usage)


@dataclass(frozen=True)
class ClockAnchor(AgentEvent):
    """A protocol moment other clocks are measured from."""

    name: Literal["session_started", "session_updated", "first_audio_append"] = "session_started"


@dataclass(frozen=True)
class ProviderError(AgentEvent):
    """The provider reported an error outside a response.

    ``data`` holds the provider's error fields, without credentials. ``refused`` names a request of the client
    that the error refuses, when the session can tell: ``"response"`` is a refused ``request_response()``,
    ``"tool_result"`` a tool result (``data["call_id"]``) the server rejected because new user input had
    cancelled the call; the session goes on. ``failure`` is set when the error is the provider's or the account's
    own: the trial ends without a result.
    """

    data: Mapping[str, Any] = field(default_factory=dict)
    refused: Literal["response", "tool_result"] | None = None
    failure: "SessionError | None" = None
    error: ModelError | None = None  # the model's own outcome (a refusal): the trial ends as ``error``


@dataclass(frozen=True)
class Notice(AgentEvent):
    """A diagnostic fact; recorded in the trace as ``x.<protocol>.<name>`` and never read by scoring."""

    name: str = ""
    data: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionClosed(AgentEvent):
    """The connection ended. ``events()`` ends after this event."""

    reason: str = ""
    by: Literal["server", "client"] = "server"


# --------------------------------------------------------------------------------------------- errors


class SessionError(Exception):
    """A failure that is not the model's: the trial gives no result.

    Raised from any session method or out of ``events()``. The adapter classifies the provider's error and the
    benchmark maps ``kind`` to an outcome without looking at provider codes: ``quota`` stops the run, ``client``
    is a defect of the adapter itself, every other kind invalidates the trial so that it can be repeated.
    """

    def __init__(self, message: str, kind: Literal["infra", "rate_limit", "quota", "protocol", "client"] = "infra",
                 *, where: Literal["connect", "setup", "send", "receive", "response", "close"] = "receive",
                 code: str | None = None, status: int | None = None, retry_after_s: float | None = None,
                 details: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.kind, self.where, self.code, self.status = kind, where, code, status
        self.retry_after_s = retry_after_s
        self.details = dict(details or {})


# --------------------------------------------------------------------------------------------- frame log


class FrameLog(Protocol):
    """Receives every protocol frame a session sends or receives; the record/replay seam."""

    def write(self, direction: Literal["send", "receive"], frame: Any) -> None: ...


# --------------------------------------------------------------------------------------------- the interface


@runtime_checkable
class AgentSession(Protocol):
    """One protocol session for one trial. See the module docstring."""

    info: SessionInfo

    async def start(self, config: SessionConfig) -> SessionRecord:
        """Connect, configure, place the initial observation and return when the session can take audio.

        Raises :class:`SessionError`. Events that arrive before it returns are kept for ``events()``.
        """

    async def send_audio(self, frame: bytes) -> None:
        """One frame of exactly ``info.audio_in.frame_ms`` of user audio. Silence is sent as zero frames."""

    def events(self) -> AsyncIterator[AgentEvent]:
        """The session's events, for a single consumer. Ends after :class:`SessionClosed`; raises
        :class:`SessionError` on a fatal transport or provider failure."""

    async def tool_result(self, result: ToolResult, observation: Observation | None = None) -> ToolDelivery:
        """Return one tool result. ``observation`` is the state after the call when the environment produced
        one separately from the result. Returns ``"acknowledged"`` when the protocol confirmed the item and
        ``"superseded"`` when the provider rejected it because new user input cancelled the call. A protocol
        that answers calls in batches returns ``"held"`` while it keeps the result for its batch (``"sent"``
        then means the batch went out) and ``"withdrawn"`` for a call the protocol withdrew: its result is
        not delivered."""

    async def request_response(self) -> None:
        """Ask the model to continue. A no-op when ``info.continuation == "auto"``."""

    def accepts_response_request(self) -> bool:
        """Whether a response may be requested now. False while the session knows the request would be refused
        or premature, for example while the server has yet to confirm the tool results it would answer."""

    async def interrupt(self, heard: Sequence[HeardAudio]) -> None:
        """The user barged in; ``heard`` says how much of each unfinished output item was played."""

    async def cancel_response(self) -> None:
        """Stop the response in progress on the server, if the protocol can."""

    async def close(self) -> Usage:
        """Close the connection and return the session's total usage."""
