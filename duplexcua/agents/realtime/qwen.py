"""Qwen-Omni-Realtime on DashScope, and servers that speak the same wire format.

Speech in, speech out and tool calls over the DashScope Realtime WebSocket API, with server voice activity
detection (``create_response`` and ``interrupt_response``). After tool results the client asks for the next
response itself.

What differs from the OpenAI Realtime format:

* The session payload is flat (``modalities``, ``voice``, ``input_audio_format``, ``turn_detection`` at the top).
* Audio in is 16 kHz PCM16 in 20 ms frames, at least 18 ms apart; audio out is 24 kHz PCM16.
* The conversation cannot be edited: no item is deleted or truncated. A barge-in stops playback locally and
  nothing is sent; older observations stay in the context.
* A function call may be announced twice (as a response output item and as a conversation item); it is issued
  once.
* When the user speaks while a tool runs, the server cancels the call. The tool output sent afterwards is
  rejected with "Unknown function call id": the result is then *superseded*, not an error
  (:meth:`QwenRealtimeSession.tool_result`). While every result waiting for a response belongs to such an
  interrupted call that the server has not confirmed, no response is requested
  (:meth:`QwenRealtimeSession.accepts_response_request`).
* A failed response ends the trial: as a provider failure, or as the model's own outcome when the provider's
  moderation stopped it.

Model profile fields: ``model``; ``host`` (the DashScope workspace host name) or ``endpoint`` (the ``wss://``
URL of a compatible server, to which ``?model=`` is appended); optional ``output_voice``, ``page`` (``user_item``:
the start observation is a user message; ``instructions``: it is appended to the instructions) and the
authentication fields of :mod:`duplexcua.agents.auth`. The key is read from ``DASHSCOPE_API_KEY``.
"""
from __future__ import annotations

import asyncio
import base64
import re
import time
from dataclasses import dataclass, replace
from typing import Any, AsyncIterator, Callable, Mapping

from ...api import (AgentEvent, AudioEnd, AudioFormat, AudioOut, FrameLog, ModelError, Notice, Observation,
                    OutputTranscript, PlaybackProbe, ProviderError, ResponseDone, ResponseStarted, SessionClosed,
                    SessionConfig, SessionError, SessionInfo, SessionRecord, SpeechStarted, SpeechStopped, ToolCall,
                    ToolCallEvent, ToolDelivery, ToolResult, ToolResultAcknowledged, TrialPolicy, Usage, text_of)
from .dashscope import (ACCOUNT_ERROR, ACCOUNT_STATUSES, CLOSE_WAIT_S, FRAME_MS, INPUT_RATE, MIN_GAP_MS, OUTPUT_RATE,
                        RATE_ERROR, RATE_STATUS, SETUP_WAIT_S, DashScopeSession, SetupContentDecision, error_objects,
                        require_object, require_string, validate_error)
from .dashscope import validate_profile as validate_dashscope_profile
from .openai import wire_tool

PROTOCOL = "qwen_realtime"
DEFAULT_MODEL, DEFAULT_VOICE = "qwen3.8-omni-flash-realtime", "Tina"
PATH = "/api-ws/v1/realtime?model={model}"
TRANSCRIPTION_MODEL = "qwen3-asr-flash-realtime"
TURN_DETECTION = {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300, "silence_duration_ms": 800,
                  "create_response": True, "interrupt_response": True}
# CNY per 1M tokens.
PRICES = {DEFAULT_MODEL: {"text_in": 1.677, "audio_in": 6.781, "image_in": 1.677, "text_out": 5.104,
                          "audio_out": 13.636}}
TOKEN_TOTALS = ("total_tokens", "input_tokens", "output_tokens")
RESPONSE_STATUSES = ("completed", "failed", "cancelled", "incomplete")
RESPONSE_REQUEST_ID = "dcx_rc{n}"
RESPONSE_REQUEST_PREFIX = "dcx_rc"
VAD_ITEM_ID = "qwen-vad-{n}"
SERVER_EVENTS = frozenset("""
session.created session.updated conversation.created conversation.item.created conversation.item.added
conversation.item.deleted input_audio_buffer.speech_started input_audio_buffer.speech_stopped
input_audio_buffer.committed input_audio_buffer.cleared conversation.item.input_audio_transcription.completed
conversation.item.input_audio_transcription.delta conversation.item.input_audio_transcription.updated
conversation.item.input_audio_transcription.failed response.created response.output_item.added
response.output_item.done response.content_part.added response.content_part.done response.audio.delta
response.audio.done response.output_audio.delta response.output_audio.done response.audio_transcript.delta
response.audio_transcript.done response.output_audio_transcript.delta response.output_audio_transcript.done
response.text.delta response.text.done response.function_call_arguments.delta
response.function_call_arguments.done response.done error
""".split())
# The service uses both spellings of the audio events.
ALIASES = {f"response.{part}.{suffix}": f"response.output_{part}.{suffix}"
           for part in ("audio", "audio_transcript") for suffix in ("delta", "done")}
ITEM_ANNOUNCED = ("conversation.item.created", "conversation.item.added")
TRANSCRIPTION_PREFIX = "conversation.item.input_audio_transcription."

INFO = SessionInfo(
    protocol=PROTOCOL, audio_in=AudioFormat(INPUT_RATE, FRAME_MS, MIN_GAP_MS), audio_out_rate=OUTPUT_RATE,
    turn_detection="server", interruption="local", continuation="explicit", output_items="server",
    output_end="item_done", speech_text="with_item", observation_edit="none", initial_observation_channel="item",
    usage_unit="tokens",
    policy=TrialPolicy(cancel_at_end=False, connection_budget=True,
                       connection_budget_check="tick", screenshots="hash_only", late_failure_overrides_outcome=True,
                       rate_limit_stops_run=True,
                       record_after_outcome=True, queued_response_gate="batch_ack", empty_finish_reply=True))


def validate_profile(profile: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for a model profile this protocol cannot run."""
    validate_dashscope_profile(profile, PROTOCOL)


def create(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
           playback_probe: PlaybackProbe | None = None, **options: Any) -> "QwenRealtimeSession":
    """The session for a model profile."""
    return QwenRealtimeSession(profile, frame_log=frame_log, playback_probe=playback_probe, **options)


def token_counts(usage: Mapping[str, Any]) -> tuple[dict[str, int], bool]:
    """Token counts of one response's usage by kind (``text_in`` ... ``audio_out`` and the three totals), and
    whether the usage is complete: the totals are present and each side's details add up to its total. The
    service writes ``*_tokens_details`` and ``*_token_details``."""
    counts: dict[str, int] = {}
    complete = all(k in usage for k in TOKEN_TOTALS)
    for side, suffix in (("input", "in"), ("output", "out")):
        details = usage.get(f"{side}_tokens_details") or usage.get(f"{side}_token_details") or {}
        modes = ("audio", "text", "image") if side == "input" else ("audio", "text")
        complete &= sum(details.get(mode + "_tokens", 0) for mode in modes) == usage.get(side + "_tokens")
        for mode in modes:
            counts[f"{mode}_{suffix}"] = details.get(mode + "_tokens", 0)
    for name in TOKEN_TOTALS:
        counts[name] = usage.get(name, 0)
    return counts, complete


@dataclass
class _Call:
    """What the session knows about one function call the model issued."""

    name: str
    response_id: str | None = None
    interrupted_by_input: bool = False  # the user spoke before the server confirmed the output
    interrupted_before_output: bool = False  # ... and had done so when the output was sent
    output_sent: bool = False
    output_sending: bool = False
    confirmed: bool = False  # the server announced the output item
    consumed: bool = False  # the server rejected the output
    issued: bool = False


class QwenRealtimeSession(DashScopeSession):
    """A Qwen-Omni-Realtime session (module docstring)."""

    info = INFO
    label = "Qwen-Realtime"
    path = PATH
    audio_deltas = ("response.audio.delta", "response.output_audio.delta")
    server_events = SERVER_EVENTS

    def __init__(self, profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
                 playback_probe: PlaybackProbe | None = None, http_session: Callable[[], Any] | None = None):
        super().__init__(profile, frame_log=frame_log, playback_probe=playback_probe, http_session=http_session)
        self.voice = profile.get("output_voice", DEFAULT_VOICE)
        self.page = profile.get("page", "user_item")
        if self.page == "instructions":
            self.info = replace(INFO, initial_observation_channel="instructions")
        self._prices = PRICES.get(self.model)
        self._calls: dict[str, _Call] = {}
        self._ack_timeout = 0.0
        self._waiting_outputs: dict[str, asyncio.Event] = {}
        self._pending_outputs: set[str] = set()  # results sent that no response has followed yet
        self._items: dict[str, dict[str, str]] = {}  # assistant message item -> {"transcript", "text"}
        self._input_transcripts: dict[str, str] = {}
        self._vad_items: dict[Any, str] = {}  # server item id of an open speech segment -> its stable id
        self._n_vad = self._n_requests = 0
        self._active: str | None = None
        self._responses: set[str] = set()
        self._done: set[str] = set()
        self._complete: set[str] = set()  # responses whose usage is complete
        self._tokens = dict.fromkeys(("text_in", "audio_in", "image_in", "text_out", "audio_out", *TOKEN_TOTALS), 0)
        self._setup_content: Mapping[str, Any] | None = None
        self.cancelled_outputs: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ setup
    def session_payload(self, config: SessionConfig) -> dict[str, Any]:
        """The ``session`` object of ``session.update``."""
        instructions = config.instructions
        if self.page == "instructions" and config.initial_observation is not None:
            instructions += "\n\n" + text_of(config.initial_observation.content)
        return self.scrub({
            "modalities": ["text", "audio"], "instructions": instructions, "voice": self.voice,
            "input_audio_format": "pcm", "output_audio_format": "pcm",
            "input_audio_transcription": {"model": TRANSCRIPTION_MODEL}, "turn_detection": dict(TURN_DETECTION),
            "tools": self._scrub_event([wire_tool(t) for t in config.tools]), "tool_choice": "auto"})

    async def start(self, config: SessionConfig) -> SessionRecord:
        self._ack_timeout = config.options.get("output_ack_timeout_s", 0.0)
        await self._connect()
        echo: Mapping[str, Any] = {}
        try:
            echo = await asyncio.wait_for(self._configure(config), SETUP_WAIT_S)
        except SetupContentDecision as decision:
            self._setup_content = decision.event
        except asyncio.TimeoutError:
            await self._abandon()
            raise SessionError(self.label + " setup timed out", "infra", where="setup") from None
        except SessionError:
            await self._abandon()
            raise
        return SessionRecord(
            model=self.scrub(self.model), voice=self.scrub(self.voice), endpoint=self.public_url(),
            session_echo=echo, tools=tuple(t.name for t in config.tools),
            notes={"page": self.page, "turn_detection": dict(TURN_DETECTION), "prices_cny_per_1m": self._prices,
                   **({"warnings": list(self.warnings)} if self.warnings else {})})

    async def _configure(self, config: SessionConfig) -> Mapping[str, Any]:
        await self._expect(("session.created",))
        await self._send({"type": "session.update", "session": self.session_payload(config)})
        echo = (await self._expect(("session.updated",)))["session"]
        if self.page == "user_item" and config.initial_observation is not None:
            text = self.scrub(text_of(config.initial_observation.content))
            await self._send({"type": "conversation.item.create", "item": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}})
            await self._expect(ITEM_ANNOUNCED)
        return echo

    # ------------------------------------------------------------------ audio in
    async def send_audio(self, frame: bytes) -> None:
        await self._send({"type": "input_audio_buffer.append", "audio": base64.b64encode(frame).decode()})

    # ------------------------------------------------------------------ validation and bookkeeping per frame
    def _validate(self, ev: dict[str, Any]) -> None:
        super()._validate(ev)
        kind = ALIASES.get(ev["type"], ev["type"])
        if kind not in SERVER_EVENTS:
            return
        if kind in ("response.created", "response.done"):
            _validate_response(ev, kind)
        elif kind in ("response.output_item.added", "response.output_item.done"):
            item = require_object(ev, "item")
            require_string(item, "type")
            require_string(item, "id")
            if item["type"] == "message":
                content = item.get("content", [])
                if not isinstance(content, list) or not all(isinstance(p, dict) for p in content):
                    raise ValueError("invalid item content")
                if any(key in part and not isinstance(part[key], str)
                       for part in content for key in ("text", "transcript")):
                    raise ValueError("invalid message text")
            elif item["type"] == "function_call" and item.get("status") == "completed":
                _validate_call(item, ("call_id", "name"))
        elif kind in ITEM_ANNOUNCED:
            item = require_object(ev, "item")
            if item.get("type") == "function_call" and item.get("status") == "completed":
                _validate_call(item, ("id", "call_id", "name"))
            elif item.get("type") == "function_call_output":
                require_string(item, "call_id")
        elif kind == "conversation.item.deleted":
            require_string(ev, "item_id")
        elif kind == "conversation.created":
            require_object(ev, "conversation")
        elif kind in ("response.content_part.added", "response.content_part.done"):
            require_object(ev, "part")
        elif kind in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
            require_string(ev, "call_id")
            if not isinstance(ev.get("delta" if kind.endswith(".delta") else "arguments"), str):
                raise ValueError("invalid function arguments")
        elif kind.startswith(TRANSCRIPTION_PREFIX):
            require_string(ev, "item_id")
            if "item" in ev:
                require_object(ev, "item")
            if "error" in ev:
                validate_error(require_object(ev, "error"))
            keys = ("transcript", "text", "delta")
            if (any(key in ev and not isinstance(ev[key], str) for key in keys)
                    or (not kind.endswith(".failed") and not any(key in ev for key in keys))):
                raise ValueError("invalid input transcript")
        elif kind.startswith(("response.output_audio", "response.text.")):
            require_string(ev, "item_id")
            if kind.endswith(".delta") and "pcm" not in ev and not isinstance(ev.get("delta"), str):
                raise ValueError("invalid delta")
            if any(key in ev and not isinstance(ev[key], str) for key in ("text", "transcript")):
                raise ValueError("invalid text")
        elif kind in ("input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped"):
            require_string(ev, "item_id")
            key = "audio_start_ms" if kind.endswith("started") else "audio_end_ms"
            if key in ev and (type(ev[key]) is not int or ev[key] < 0):
                raise ValueError("invalid VAD timestamp")
        if "response_id" in ev:
            require_string(ev, "response_id")

    def _meter(self, ev: dict[str, Any]) -> None:
        """The function-call state and the usage, updated when a frame arrives: whether a later error is the
        rejection of an interrupted call's output depends on what the server had said by then."""
        kind, item = ev["type"], ev.get("item") or {}
        announced = kind in ITEM_ANNOUNCED
        if kind == "input_audio_buffer.speech_started" or (announced and item.get("role") == "user"):
            for call in self._calls.values():
                if not call.confirmed and not call.consumed:
                    call.interrupted_by_input = True
        if announced and item.get("type") == "function_call_output" and item["call_id"] in self._calls:
            self._calls[item["call_id"]].confirmed = True
            if waiter := self._waiting_outputs.get(item["call_id"]):
                waiter.set()
        if ((kind == "response.output_item.done" or announced) and item.get("type") == "function_call"
                and item.get("status") == "completed"):
            call = self._calls.setdefault(item["call_id"], _Call(item["name"]))
            if ev.get("response_id") is not None:
                call.response_id = ev["response_id"]
        if kind in ("response.created", "response.done"):
            response = ev["response"]
            self._responses.add(response["id"])
            if kind == "response.done" and response["id"] not in self._done:
                self._done.add(response["id"])
                self._add_usage(response["id"], response.get("usage"))

    def _add_usage(self, response_id: str, usage: Mapping[str, Any] | None) -> None:
        if not usage:
            return
        counts, complete = token_counts(usage)
        for key, n in counts.items():
            self._tokens[key] += n
        if complete:
            self._complete.add(response_id)

    # ------------------------------------------------------------------ rejected requests
    @staticmethod
    def _rejected_call_id(ev: Mapping[str, Any]) -> str | None:
        err = ev.get("error")
        if not isinstance(err, dict) or err.get("param") != "call_id":
            return None
        match = re.fullmatch(r"Unknown function call id: (\S+)", str(err.get("message") or ""))
        return match[1] if match else None

    def _is_benign_error(self, ev: Mapping[str, Any]) -> bool:
        """An error that only says the user's new input cancelled a request of ours: the refusal of a response
        request, or the rejection of the output of a call the user interrupted. An account or rate-limit
        failure is never benign."""
        err = ev.get("error")
        if ev.get("type") != "error" or not isinstance(err, dict) or err.get("type") != "invalid_request_error":
            return False
        fields = error_objects(ev)
        details = " ".join(str(obj[k]) for obj in fields for k in ("code", "type", "reason", "message")
                           if isinstance(obj.get(k), (str, int)))
        if (any(str(obj.get("status")) in ACCOUNT_STATUSES | {RATE_STATUS} for obj in fields)
                or ACCOUNT_ERROR.search(details) or RATE_ERROR.search(details)):
            return False
        if (err.get("param") == "response" and str(err.get("event_id") or "").startswith(RESPONSE_REQUEST_PREFIX)
                and "cancelled by new input" in str(err.get("message") or "").lower()):
            return True
        call = self._calls.get(self._rejected_call_id(ev))
        return bool(call and (call.output_sent or call.output_sending) and call.interrupted_by_input
                    and call.interrupted_before_output and not call.confirmed and not call.consumed)

    def _refusal(self, t: float, ev: Mapping[str, Any]) -> ProviderError:
        """The event for a benign error (:meth:`_is_benign_error`)."""
        err, call_id = ev["error"], self._rejected_call_id(ev)
        data = {"error_type": err["type"], "code": err.get("code"), "param": err["param"],
                "event_id": err.get("event_id") or ev.get("event_id"), "message": err["message"]}
        if call_id is None:
            return ProviderError(t, data=data, refused="response")
        call = self._calls[call_id]
        call.consumed = True
        if waiter := self._waiting_outputs.get(call_id):
            waiter.set()
        self._pending_outputs.discard(call_id)
        data.update(call_id=call_id, tool_name=call.name, response_id=call.response_id, output_delivered=False)
        self.cancelled_outputs.append(dict(data))
        return ProviderError(t, data=data, refused="tool_result")

    # ------------------------------------------------------------------ events
    async def events(self) -> AsyncIterator[AgentEvent]:
        if self._setup_content is not None:
            yield self._model_error(time.monotonic(), self._setup_content, during="setup")
            await asyncio.Event().wait()  # the trial ends on that event; nothing more is read
        for t, ev in self._preclock:
            for out in self._decode(t, ev):
                yield out
        self._preclock.clear()
        while True:
            try:
                ev = await self._receive()
            except SessionError as exc:
                if exc.kind == "protocol":
                    yield Notice(time.monotonic(), name="protocol_diagnostic", data={"error": str(exc)})
                raise
            if ev is None:
                break
            for out in self._decode(time.monotonic(), ev):
                yield out
        yield SessionClosed(time.monotonic(), reason=self.scrub(self._transport.closed or ""), by="server")

    def _model_error(self, t: float, ev: Mapping[str, Any], **extra: Any) -> ProviderError:
        """A content decision of the provider: the model's outcome, which ends the trial as ``error``."""
        raw = {k: v for k, v in ev.items() if k != "pcm"}
        return ProviderError(t, data={"raw_event": raw, **extra},
                             error=ModelError("content", str((ev.get("error") or {}).get("message") or "")))

    def _decode(self, t: float, ev: dict[str, Any]) -> list[AgentEvent]:
        kind = ev["type"]
        if kind not in SERVER_EVENTS:
            return [Notice(t, name="unknown_event", data={"event_type": kind})]
        if kind == "conversation.item.deleted":
            return []
        if kind == "error":
            if self._is_benign_error(ev):
                return [self._refusal(t, ev)]
            failure = self._failure(ev)
            if failure is not None:
                raise failure
            return [self._model_error(t, ev)]
        if kind == "response.created":
            self._pending_outputs.clear()
            self._active = ev["response"]["id"]
            return [ResponseStarted(t, response_id=self._active)]
        if kind in ITEM_ANNOUNCED:
            item = ev["item"]
            if item.get("type") == "function_call":
                return self._call_issued(t, ev)
            if item.get("type") == "function_call_output":
                return [ToolResultAcknowledged(t, call_id=item["call_id"])]
            return []
        if kind == "response.done":
            return self._response_done(t, ev)
        if kind.startswith(TRANSCRIPTION_PREFIX):
            item_id = ev.get("item_id")
            text = ev.get("transcript", ev.get("text", self._input_transcripts.get(item_id, "") + ev.get("delta", "")))
            self._input_transcripts[item_id] = text
            return [Notice(t, name="input_transcript", data={"item_id": item_id, "transcript": text,
                                                              "event_type": kind})]
        kind = ALIASES.get(kind, kind)
        if kind in ("response.text.delta", "response.text.done", "response.output_audio_transcript.done"):
            item = self._items.setdefault(ev["item_id"], {"transcript": "", "text": ""})
            if kind == "response.text.delta":
                item["text"] += ev.get("delta", "")
            elif kind == "response.text.done":
                item["text"] = ev.get("text") or item["text"]
            elif ev.get("transcript"):
                item["transcript"] = ev["transcript"]
            return []
        if kind == "input_audio_buffer.speech_started":
            self._n_vad += 1
            stable = self._vad_items[ev.get("item_id")] = VAD_ITEM_ID.format(n=self._n_vad)
            return [SpeechStarted(t, item_id=stable, audio_ms=ev.get("audio_start_ms"),
                                  server_item_id=ev.get("item_id"))]
        if kind == "input_audio_buffer.speech_stopped":
            return [SpeechStopped(t, item_id=self._vad_items.pop(ev.get("item_id"), None),
                                  audio_ms=ev.get("audio_end_ms"), server_item_id=ev.get("item_id"))]
        if kind == "response.output_item.added" and ev["item"].get("type") == "message":
            self._items.setdefault(ev["item"]["id"], {"transcript": "", "text": ""})
        elif kind == "response.output_audio.delta":
            self._items.setdefault(ev["item_id"], {"transcript": "", "text": ""})
            return [AudioOut(t, response_id=ev.get("response_id"), item_id=ev["item_id"], pcm=ev["pcm"],
                             sample_rate=OUTPUT_RATE)]
        elif kind == "response.output_audio_transcript.delta":
            item = self._items.setdefault(ev["item_id"], {"transcript": "", "text": ""})
            item["transcript"] += ev.get("delta", "")
        elif kind == "response.output_audio.done":
            return [AudioEnd(t, response_id=ev.get("response_id"), item_id=ev["item_id"])]
        elif kind == "response.output_item.done":
            return self._item_done(t, ev)
        return []

    def _item_done(self, t: float, ev: Mapping[str, Any]) -> list[AgentEvent]:
        item, rid = ev["item"], ev.get("response_id")
        if item.get("type") == "message":
            known = self._items.setdefault(item["id"], {"transcript": "", "text": ""})
            content = item.get("content", [])
            text = next((p["transcript"] for p in content if p.get("transcript")), None)
            if text is None:
                text = known["transcript"] or known["text"] or "".join(p.get("text", "") for p in content)
            return [AudioEnd(t, response_id=rid, item_id=item["id"]),
                    OutputTranscript(t, response_id=rid, item_id=item["id"], text=text, final=True,
                                     status=item.get("status"))]
        if item.get("type") == "function_call" and item.get("status") == "completed":
            return self._call_issued(t, ev)
        return []

    def _call_issued(self, t: float, ev: Mapping[str, Any]) -> list[AgentEvent]:
        """A completed function call, issued once however often the server announces it. An announcement
        without a response id belongs to the response in progress."""
        item = ev["item"]
        if item.get("status") != "completed":
            return []
        call = self._calls[item["call_id"]]
        if call.issued:
            return []
        call.issued = True
        if call.response_id is None:
            call.response_id = self._active
        return [ToolCallEvent(t, call=ToolCall(call_id=item["call_id"], name=item["name"],
                                               arguments=item.get("arguments") or "{}",
                                               response_id=call.response_id, item_id=item.get("id")))]

    def _response_done(self, t: float, ev: Mapping[str, Any]) -> list[AgentEvent]:
        response = ev["response"]
        rid, status = response["id"], response["status"]
        if self._active == rid:
            self._active = None
        raw = response.get("usage") or {}
        counts, complete = token_counts(raw) if raw else ({}, False)
        failure = error = None
        out: list[AgentEvent] = []
        if status == "failed":
            failure = self._failure(ev)
            if failure is None:
                error = ModelError("content", str(((response.get("status_details") or {}).get("error") or {})
                                                  .get("message") or ""))
                out.append(Notice(t, name="model_error", data={"raw_event": dict(ev)}))
            else:
                failure.where = "response"
        out.append(ResponseDone(t, response_id=rid, status=status,
                                usage=Usage(tokens=counts, complete=complete, raw=raw),
                                output_items=tuple(o.get("id") for o in response.get("output") or []),
                                error=error, failure=failure, details=response.get("status_details")))
        return out

    # ------------------------------------------------------------------ client actions
    async def tool_result(self, result: ToolResult, observation: Observation | None = None) -> ToolDelivery:
        """Send one function output. Returns ``"superseded"`` when the server has already rejected the output
        of this call (the user's new input cancelled the call)."""
        call = self._calls.get(result.call_id)
        event = {"type": "conversation.item.create", "item": {
            "type": "function_call_output", "call_id": result.call_id, "output": self.scrub(text_of(result.content))}}
        async with self._send_lock:
            # Sampled once competing audio sends have released the connection.
            if call is not None:
                call.interrupted_before_output = call.interrupted_by_input
                call.output_sending = True
            try:
                await self._send_locked(event)
            except BaseException:
                if call is not None:
                    call.output_sending = False
                    if not call.output_sent:
                        call.interrupted_before_output = False
                    if call.consumed:
                        self._diagnostic("Unknown function call id rejection during failed output send: "
                                         + result.call_id)
                raise
            if call is not None:
                call.output_sent, call.output_sending = True, False
        if self._ack_timeout:
            if call is None:
                raise SessionError("Unrecognized tool output", "protocol", where="send")
            # The receiver can confirm or reject a result even before send returns.
            if not call.consumed and not call.confirmed:
                waiter = self._waiting_outputs[result.call_id] = asyncio.Event()
                try:
                    await asyncio.wait_for(waiter.wait(), self._ack_timeout)
                except asyncio.TimeoutError:
                    raise SessionError("Tool output acknowledgement timed out", "infra", where="receive") from None
                finally:
                    self._waiting_outputs.pop(result.call_id, None)
            return "superseded" if call.consumed else "acknowledged"
        if call is not None and call.consumed:
            return "superseded"
        self._pending_outputs.add(result.call_id)
        return "sent"

    def accepts_response_request(self) -> bool:
        """False while every result waiting for a response belongs to a call the user interrupted and the server
        has not confirmed: the server either rejects such a result or answers the user's new turn itself."""
        calls = [self._calls.get(call_id) for call_id in self._pending_outputs]
        return not calls or any(c is None or not c.interrupted_by_input or c.confirmed for c in calls)

    async def request_response(self) -> None:
        self._n_requests += 1
        await self._send({"type": "response.create", "event_id": RESPONSE_REQUEST_ID.format(n=self._n_requests)})

    async def close(self) -> Usage:
        """Wait at most ``CLOSE_WAIT_S`` for the end (and the usage) of responses still open, close the socket
        and return the session's usage. A provider failure seen at any time is raised once everything is
        closed, with the usage in ``details["usage"]``."""
        close_error = await self._shutdown()
        cost = None if self._prices is None else sum(
            self._tokens[k] * self._prices[k] for k in self._tokens if k in self._prices) / 1e6
        usage = Usage(tokens=dict(self._tokens), seconds={"connection": round(self.connection_seconds(), 3)},
                      cost=cost, currency="CNY" if cost is not None else None,
                      complete=bool(self._responses and self._responses == self._complete),
                      raw={"n_responses": len(self._responses), "protocol_errors": self.protocol_errors,
                           "unknown_server_events": dict(self.unknown_events),
                           "cancelled_tool_outputs": list(self.cancelled_outputs), "close_error": close_error})
        if self._late_failure is not None:
            failure = self._late_failure
            raise SessionError(str(failure), failure.kind, where="close", code=failure.code, status=failure.status,
                               details={**failure.details, "usage": usage})
        return usage

    async def _shutdown(self) -> str | None:
        close_error = None
        if self._transport is not None and self._late_failure is None and self._setup_content is None:
            try:
                await asyncio.wait_for(self._drain(), CLOSE_WAIT_S)
            except (SessionError, asyncio.TimeoutError) as exc:
                close_error = self.scrub(f"{type(exc).__name__}: {exc}")
        return await self._close_socket() or close_error

    async def _drain(self) -> None:
        """Read until every response that began has ended. A completion call can be executed between a
        response's last item and its end."""
        while self._responses - self._done and self._transport.closed is None:
            ev = await self._receive()
            if ev is None:
                break
            if ev["type"] == "response.done" and ev["response"]["status"] == "failed":
                failure = self._failure(ev)
                if failure is not None:
                    raise failure
            elif ev["type"] == "error":
                if self._is_benign_error(ev):
                    self._refusal(time.monotonic(), ev)
                else:
                    failure = self._failure(ev)
                    if failure is not None:
                        raise failure


def _validate_call(item: Mapping[str, Any], required: tuple[str, ...]) -> None:
    for key in required:
        require_string(item, key)
    if "arguments" in item and not isinstance(item["arguments"], str):
        raise ValueError("invalid function arguments")


def _validate_response(ev: dict[str, Any], kind: str) -> None:
    response = require_object(ev, "response")
    require_string(response, "id")
    if kind == "response.done" and response.get("status") not in RESPONSE_STATUSES:
        raise ValueError("invalid response status")
    if response.get("status_details") is not None:
        if isinstance(response["status_details"], str):
            response["status_details"] = {"reason": response["status_details"]}
        require_object(response, "status_details")
    for obj in (ev, response, response.get("status_details") or {}):
        if obj.get("error") is not None:
            validate_error(require_object(obj, "error"))
    output = response.get("output")
    if output is not None:
        if not isinstance(output, list) or not all(isinstance(o, dict) for o in output):
            raise ValueError("invalid response output")
        for item in output:
            if "id" in item:
                require_string(item, "id")
    if response.get("usage") is not None:
        usage = require_object(response, "usage")
        for key, counts in usage.items():
            if key.endswith(("_token_details", "_tokens_details")) and counts is not None:
                require_object(usage, key)
                if any(type(v) is not int or v < 0 for k, v in counts.items() if k.endswith("_tokens")):
                    raise ValueError("invalid token count")
            elif key.endswith("_tokens") and (type(counts) is not int or counts < 0):
                raise ValueError("invalid token count")
