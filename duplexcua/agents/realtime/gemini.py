"""Gemini Live: bidirectional audio with server-side activity detection and tool calls in batches.

The session speaks the ``BidiGenerateContent`` WebSocket protocol. Its shape, as far as the benchmark is
concerned:

* The first frame is ``setup`` (model, voice, tools as function declarations with upper-case schema types,
  system instruction, input and output transcription, automatic activity detection); the server answers
  ``setupComplete``. The start observation is a ``clientContent`` turn with ``turnComplete`` false, or is
  appended to the system instruction (profile field ``page``).
* User audio is 16 kHz PCM16 in 20 ms ``realtimeInput`` frames, silence included. The server reports the
  user's speech as ``voiceActivity`` with offsets into that stream.
* The protocol has no response ids. A response is one visible model turn: it opens at the first model part,
  output transcript or tool call and closes at ``turnComplete``; the session names it ``gemini-r<n>``.
  ``serverContent.interrupted`` means the server cut the turn: it ends as ``cancelled`` at its
  ``turnComplete`` (or at the end of the user's speech, whichever comes first), and tool calls that arrive for
  it afterwards are not issued.
* Tool calls arrive in batches (``toolCall.functionCalls``) and are answered with one ``toolResponse`` per
  batch, sent when every call of the batch that the server has not withdrawn (``toolCallCancellation``) has a
  result. The model continues by itself.
* Nothing can be edited in the model's context, and there is no request to continue or to cancel.
* Usage is the ``usageMetadata`` of each ``turnComplete``, summed. :meth:`GeminiLiveSession.close` sends the
  close frame itself and keeps reading until the server's reply, so that a last usage packet is counted.

Failures. A close or an ``error`` frame ends the session with a provider failure: the account's (``quota``), a
rate limit (``rate_limit``) or any other (``infra``); :func:`classify_failure` prefers the structured reason
and quota fields over the message.

Model profile fields: ``model``; optional ``endpoint`` (the ``wss://`` URL of the service; default the official
one), ``output_voice``, ``page`` (``client_content``, the default, or ``system_instruction``) and the
authentication fields of :mod:`duplexcua.agents.auth` (default: the bare key in ``x-goog-api-key``). The key is
read from ``GEMINI_API_KEY``.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import re
import time
import warnings
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Mapping, Sequence
from urllib.parse import urlsplit

from ...api import (AgentEvent, AudioFormat, AudioOut, FrameLog, InputTranscript, Notice, Observation,
                    OutputInterrupted, OutputTranscript, PlaybackProbe, ProviderError, ResponseDone, ResponseStarted,
                    SessionConfig, SessionError, SessionInfo, SessionRecord, SpeechStarted, SpeechStopped, ToolCall,
                    ToolCallCancelled, ToolCallEvent, ToolDelivery, ToolResult, ToolSpec, TrialPolicy, Usage, text_of)
from ..auth import PROFILE_FIELDS, auth_headers, key_variable, validate_auth
from ..base import BaseSession
from ..transport import ConnectError, proxy_for

PROTOCOL = "gemini_live"
OFFICIAL_URL = ("wss://generativelanguage.googleapis.com/ws/"
                "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
OFFICIAL_HOST = "generativelanguage.googleapis.com"
KEY_ENV = "GEMINI_API_KEY"
DEFAULT_MODEL, DEFAULT_VOICE = "gemini-4-live", "Aoede"
DEFAULT_AUTH = {"auth_header": "x-goog-api-key", "auth_format": "{key}"}
INPUT_RATE, FRAME_MS, OUTPUT_RATE = 16000, 20, 24000
INPUT_MIME = "audio/pcm;rate=16000"
OUTPUT_MIMES = ("audio/pcm", "audio/pcm;rate=24000")
PAGE_CHANNELS = ("client_content", "system_instruction")
CONNECT_TIMEOUT_S = 10.0
SETUP_TIMEOUT_S = 10.0
CLOSE_TIMEOUT_S = 2.0  # for the close handshake, and again for releasing the transport
HEARTBEAT_S = 20.0
COMPRESSION = 15
NORMAL_CLOSE, NO_STATUS_CLOSE, ABNORMAL_CLOSE = 1000, 1005, 1006
RESPONSE_ID = "gemini-r{n}"
VAD_ITEM_ID = "gemini-u{n}"
MALFORMED_CALL = "Malformed Gemini function call (id, name or args)"
# Reasons of google.rpc.ErrorInfo that mean the account cannot be used at all.
PERMANENT_REASONS = frozenset({"UNAUTHENTICATED", "PERMISSION_DENIED", "API_KEY_INVALID", "API_KEY_EXPIRED",
                               "BILLING_DISABLED", "SERVICE_DISABLED", "CONSUMER_INVALID"})
ACCOUNT_MESSAGES = ("api key not valid", "invalid api key", "api key expired", "billing is disabled",
                    "billing must be enabled", "insufficient quota", "daily quota", "per day", "perday",
                    "credits are depleted", "spending cap")
MESSAGE_STATUSES = (None, "INVALID_ARGUMENT", "RESOURCE_EXHAUSTED", "socket_closed", "WSServerHandshakeError")
ACCOUNT_HTTP_STATUSES = (401, 403)

INFO = SessionInfo(
    protocol=PROTOCOL, audio_in=AudioFormat(INPUT_RATE, FRAME_MS), audio_out_rate=OUTPUT_RATE,
    turn_detection="server", interruption="server", continuation="auto", output_items="per_response",
    output_end="response_done", speech_text="with_item", observation_edit="none",
    initial_observation_channel="item", usage_unit="tokens",
    policy=TrialPolicy(cancel_at_end=False, malformed_call_limit=3, speak_turn_opens_on="response_completed",
                       idle_reset_at="execution", quiet_after_tool_result=True))


def validate_profile(profile: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for a model profile this protocol cannot run."""
    allowed = {"protocol", "model", "endpoint", "output_voice", "page", *PROFILE_FIELDS}
    if set(profile) - allowed or "model" not in profile:
        raise ValueError(f"invalid {PROTOCOL} fields. Required: ['model', 'protocol']. Optional: "
                         f"{sorted(allowed - {'model', 'protocol'})}")
    if "endpoint" in profile:
        parsed = urlsplit(profile["endpoint"])
        if (parsed.scheme not in ("ws", "wss") or not parsed.hostname or parsed.username is not None
                or re.search(r"[\s\\?#{}\x00-\x1f\x7f]", profile["endpoint"])):
            raise ValueError("endpoint must be a credential-free WS(S) URL without query or fragment")
    if profile.get("page", PAGE_CHANNELS[0]) not in PAGE_CHANNELS:
        raise ValueError(f"page must be one of {PAGE_CHANNELS}")
    validate_auth(profile)


def create(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
           playback_probe: PlaybackProbe | None = None, **options: Any) -> "GeminiLiveSession":
    """The session for a model profile."""
    return GeminiLiveSession(profile, frame_log=frame_log, playback_probe=playback_probe, **options)


def declaration(spec: ToolSpec) -> dict[str, Any]:
    """A tool as a function declaration: JSON Schema without ``$schema`` / ``additionalProperties`` and with
    upper-case type names. A tool without properties is declared without parameters."""
    def schema(s: Mapping[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in s.items() if k not in ("$schema", "additionalProperties")}
        if "type" in out:
            out["type"] = out["type"].upper()
        if "properties" in out:
            out["properties"] = {k: schema(v) for k, v in out["properties"].items()}
        if "items" in out:
            out["items"] = schema(out["items"])
        if "anyOf" in out:
            out["anyOf"] = [schema(v) for v in out["anyOf"]]
        return out

    out: dict[str, Any] = {"name": spec.name, "description": spec.description}
    if spec.parameters.get("properties"):
        out["parameters"] = schema(spec.parameters)
    return out


def classify_failure(where: str, code: Any, status: Any, message: str,
                     details: Sequence[Any] = ()) -> SessionError:
    """The provider failure an error stands for. Structured reasons and quota ids decide first: a per-day quota
    or a permanent reason is the account's, a per-minute quota or a rate-limit reason is a rate limit; then
    the status and HTTP code; the message only for statuses that carry no better evidence."""
    reasons = {d.get("reason") for d in details if isinstance(d, dict)}
    quota = [v.get("quotaId", "").lower() for d in details if isinstance(d, dict)
             for v in d.get("violations", []) if isinstance(v, dict)]
    if any("perday" in q for q in quota) or reasons & PERMANENT_REASONS:
        account, rate = True, False
    elif "RATE_LIMIT_EXCEEDED" in reasons or any("perminute" in q for q in quota):
        account, rate = False, True
    elif "QUOTA_EXCEEDED" in reasons or status in PERMANENT_REASONS or code in ACCOUNT_HTTP_STATUSES:
        account, rate = True, False
    else:
        reason = message.lower()
        account = status in MESSAGE_STATUSES and any(s in reason for s in ACCOUNT_MESSAGES)
        rate = code == 429 or status == "RESOURCE_EXHAUSTED" or "rate limit" in reason
    text = f"Gemini {where} ({code}, {status}): {message}"
    if account:
        return SessionError(text, "quota", status=code if isinstance(code, int) else None)
    if rate:
        return SessionError(text, "rate_limit", status=code if isinstance(code, int) else None, details={
            "rate_limit": {"where": where, "type": status, "code": code, "message": message,
                           "retry_after_s": None}})
    return SessionError(text, "infra", status=code if isinstance(code, int) else None)


def add_usage(total: dict[str, Any], packet: Mapping[str, Any]) -> None:
    """Add one ``usageMetadata`` packet to ``total``: token counts, and per-modality counts of the details."""
    for k, v in packet.items():
        if k.endswith("TokenCount") and isinstance(v, int):
            total[k] = total.get(k, 0) + v
        elif k.endswith("TokensDetails") and isinstance(v, list):
            counts = total.setdefault(k, {})
            for part in v:
                modality = part.get("modality", "UNKNOWN")
                counts[modality] = counts.get(modality, 0) + part.get("tokenCount", 0)


@dataclass
class _Call:
    """One call of a batch, until the batch is answered."""

    key: Any
    call_id: Any
    name: Any
    response_id: str
    state: str = "queued"  # queued | answered | withdrawn
    response: dict[str, Any] | None = None


@dataclass
class _Turn:
    """The open response."""

    response_id: str
    interrupted: bool = False


@dataclass
class _Batch:
    calls: list[_Call] = field(default_factory=list)


class GeminiLiveSession(BaseSession):
    """A Gemini Live session (module docstring).

    ``http_session`` is a factory of the HTTP client session (an ``aiohttp.ClientSession`` or an object with
    the same ``ws_connect`` / ``close``). Tool calls that arrive for a turn the server has cut are not issued.
    """

    info = INFO

    def __init__(self, profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
                 playback_probe: PlaybackProbe | None = None, http_session: Callable[[], Any] | None = None):
        super().__init__(frame_log=frame_log, playback_probe=playback_probe)
        validate_profile({"protocol": PROTOCOL, **profile})
        self.model = profile["model"]
        self.voice = profile.get("output_voice", DEFAULT_VOICE)
        self.url = profile.get("endpoint", OFFICIAL_URL)
        self.page = profile.get("page", PAGE_CHANNELS[0])
        self._auth = {**DEFAULT_AUTH, **{k: profile[k] for k in PROFILE_FIELDS if k in profile}}
        self._http_session = http_session or self._default_http_session
        self._proxied = http_session is None  # an injected client decides its own route
        self.warnings: list[str] = []
        if (urlsplit(self.url).hostname or "") != OFFICIAL_HOST:
            self.warnings.append(f"endpoint host is not {OFFICIAL_HOST}: the key and the trial's data are sent "
                                 "to it")
        self._key: str | None = None
        self.key_env = key_variable(profile, KEY_ENV)
        self._http = self._ws = None
        self._send_lock = asyncio.Lock()
        self._peer_code: int | None = None
        self._peer_reason = ""
        self._connected_at: float | None = None
        self._connection_s: float | None = None
        self._turn: _Turn | None = None
        self._n_responses = self._n_vad = self._n_batches = 0
        self._vad_item: str | None = None
        self._pending: dict[Any, _Call] = {}  # calls of batches that have not been answered
        self._batches: dict[str, _Batch] = {}
        self._call_batch: dict[Any, str] = {}
        self._usage: dict[str, Any] = {}
        self._usage_open = self._missing_usage = False
        self.usage_packets = 0
        self.close_warning: str | None = None
        self.close_code: int | None = None

    # ------------------------------------------------------------------ helpers
    def secrets(self) -> tuple[str, ...]:
        return (self._key,) if self._key else ()

    def scrub(self, value: Any) -> Any:
        """``value`` without the key, in strings, lists and mappings (keys included)."""
        if isinstance(value, str):
            return value.replace(self._key, "***") if self._key else value
        if isinstance(value, Mapping):
            return {self.scrub(k): self.scrub(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.scrub(v) for v in value]
        return value

    @staticmethod
    def _default_http_session() -> Any:
        import aiohttp

        async def refuse(session: Any, context: Any, params: Any) -> None:
            # The WebSocket upgrade runs through the HTTP redirect loop; this runs before the next request.
            raise SessionError(f"Gemini upgrade redirected (HTTP {params.response.status})", "infra",
                               where="connect")

        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(refuse)
        return aiohttp.ClientSession(trace_configs=[trace])

    def connection_seconds(self) -> float | None:
        if self._connection_s is not None:
            return self._connection_s
        return None if self._connected_at is None else time.monotonic() - self._connected_at

    # ------------------------------------------------------------------ setup
    async def start(self, config: SessionConfig) -> SessionRecord:
        for message in self.warnings:
            warnings.warn(message, stacklevel=2)
        self._key = os.environ.get(self.key_env)
        if not self._key:
            raise SessionError(f"{self.key_env} is not set", "quota", where="connect")
        try:
            route = {"proxy": proxy} if self._proxied and (proxy := proxy_for(self.url)) else {}
        except ConnectError as exc:
            raise SessionError(str(exc), "infra", where="connect") from None
        self._http = self._http_session()
        try:
            self._ws = await asyncio.wait_for(self._http.ws_connect(
                self.url, headers=auth_headers(self._auth, self._key), max_msg_size=0, autoclose=False,
                heartbeat=HEARTBEAT_S, compress=COMPRESSION, **route), CONNECT_TIMEOUT_S)
        except Exception as exc:  # a handshake exception may carry the request headers
            await self._http.close()
            failure = classify_failure("handshake", getattr(exc, "status", None), type(exc).__name__,
                                       self.scrub(str(exc)))
            failure.where = "connect"
            raise failure from None
        self._connected_at = time.monotonic()
        try:
            return await asyncio.wait_for(self._configure(config), SETUP_TIMEOUT_S)
        except asyncio.TimeoutError:
            await self.close()
            raise SessionError("Gemini setup timed out", "infra", where="setup") from None
        except BaseException:
            await self.close()  # a caller that gets no session may not close one
            raise

    async def _configure(self, config: SessionConfig) -> SessionRecord:
        page = None
        if config.initial_observation is not None:
            page = self.scrub(text_of(config.initial_observation.content))
        instructions = config.instructions
        if page is not None and self.page == "system_instruction":
            instructions += "\n\n" + page
        setup = self.scrub({
            "model": "models/" + self.model.removeprefix("models/"),
            "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {
                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self.voice}}}},
            "tools": [{"functionDeclarations": [declaration(t) for t in config.tools]}],
            "systemInstruction": {"parts": [{"text": instructions}]},
            "inputAudioTranscription": {}, "outputAudioTranscription": {},
            "realtimeInputConfig": {"automaticActivityDetection": {"disabled": False}}})
        await self._send({"setup": setup})
        while True:
            event = await self._receive("setup")
            if "error" in event:
                raise self._error_failure(event, "setup")
            if "setupComplete" in event:
                break
        if page is not None and self.page == "client_content":
            await self._send({"clientContent": {"turns": [{"role": "user", "parts": [{"text": page}]}],
                                                "turnComplete": False}})
        return SessionRecord(model=self.model, voice=self.voice, endpoint=self.url, session_echo={"setup": setup},
                             tools=tuple(t.name for t in config.tools),
                             notes={"start_page_channel": self.page, "input_rate": INPUT_RATE,
                                    "frame_ms": FRAME_MS, "output_rate": OUTPUT_RATE, "pricing": None,
                                    "warnings": list(self.warnings)})

    # ------------------------------------------------------------------ transport
    async def _send(self, event: Mapping[str, Any]) -> None:
        import aiohttp

        try:
            async with self._send_lock:
                self.frame_log.write("send", event)
                await self._ws.send_str(json.dumps(event, ensure_ascii=False))
        except (aiohttp.ClientError, OSError) as exc:
            failure = classify_failure("send", self._peer_code, "socket_closed",
                                       self._peer_reason or self.scrub(str(exc)))
            failure.where = "send"
            raise failure from None

    async def _read_frame(self, where: str) -> str | bytes | None:
        """The next frame's data, or None once the peer closed (its close details are kept)."""
        from aiohttp import WSMsgType

        while True:
            msg = await self._ws.receive()
            if msg.type in (WSMsgType.BINARY, WSMsgType.TEXT):
                return msg.data
            if msg.type == WSMsgType.CLOSE:
                self._peer_code = msg.data or NO_STATUS_CLOSE  # an empty close payload
                self._peer_reason = self.scrub(msg.extra or "")
                return None
            if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSING, WSMsgType.CLOSED):
                error = msg.extra or msg.data or self._ws.exception()
                if error:
                    raise classify_failure(where, self._ws.close_code, "socket_closed", self.scrub(str(error)))
                return None

    async def _receive(self, where: str) -> dict[str, Any]:
        """The next server event. Raises the provider failure a closed socket stands for."""
        import aiohttp

        try:
            data = await self._read_frame(where)
        except (aiohttp.ClientError, OSError) as exc:
            raise classify_failure(where, self._ws.close_code, "socket_closed", self.scrub(str(exc))) from None
        if data is None:
            raise classify_failure(where, self._peer_code, "socket_closed",
                                   self._peer_reason if self._peer_code is not None else "no close frame")
        return self._record_frame(data)

    def _record_frame(self, data: str | bytes) -> dict[str, Any]:
        """Decode, scrub and log one frame and account for its usage."""
        try:
            event = json.loads(data)
        except (UnicodeDecodeError, ValueError):
            self.frame_log.write("receive", {"invalid_json_length": len(data)})
            raise SessionError("Gemini sent invalid JSON", "infra") from None
        event = self.scrub(event)  # decoded strings, so that a JSON escape cannot hide the key
        update = event.get("sessionResumptionUpdate") if isinstance(event, dict) else None
        if isinstance(update, dict):
            for name in update:
                if name.lower().endswith("handle"):
                    update[name] = "<masked>"
        self.frame_log.write("receive", event)
        if not isinstance(event, dict):
            raise SessionError("Gemini sent a non-object event", "infra")
        content = event.get("serverContent", {})
        if content.get("modelTurn") or content.get("outputTranscription") or event.get("toolCall"):
            self._usage_open = True
        usage = event.get("usageMetadata")
        if "error" in event:
            self._missing_usage = True
        if usage is not None:
            self.usage_packets += 1
            self._usage_open = True
        if content.get("turnComplete"):
            if isinstance(usage, dict) and isinstance(usage.get("totalTokenCount"), int):
                add_usage(self._usage, usage)
            else:
                self._missing_usage = True
            self._usage_open = False
        return event

    def _error_failure(self, event: Mapping[str, Any], where: str) -> SessionError:
        err = event["error"]
        if not isinstance(err, dict):
            return SessionError(f"Malformed Gemini error during {where}", "infra")
        return classify_failure(where, err.get("code"), err.get("status"), err.get("message", ""),
                                err.get("details") or ())

    # ------------------------------------------------------------------ audio in
    async def send_audio(self, frame: bytes) -> None:
        await self._send({"realtimeInput": {"audio": {"mimeType": INPUT_MIME,
                                                      "data": base64.b64encode(frame).decode("ascii")}}})

    # ------------------------------------------------------------------ events
    async def events(self) -> AsyncIterator[AgentEvent]:
        while True:
            event = await self._receive("episode")
            if "error" in event:
                err = event["error"] if isinstance(event["error"], dict) else {}
                yield ProviderError(time.monotonic(), data={
                    "error_type": err.get("status"), "code": err.get("code"), "param": None, "event_id": None,
                    "message": err.get("message", "")}, failure=self._error_failure(event, "episode"))
                return
            for out in self._decode(event):
                yield out

    def _start_response(self, t: float, out: list[AgentEvent]) -> _Turn:
        if self._turn is None:
            self._n_responses += 1
            self._turn = _Turn(RESPONSE_ID.format(n=self._n_responses))
            out.append(ResponseStarted(t, response_id=self._turn.response_id, requested=False))
        return self._turn

    def _end_response(self, t: float, out: list[AgentEvent], status: str, usage: Any = None) -> None:
        turn, self._turn = self._turn, None
        if turn is None:
            return
        counts: dict[str, Any] = {}
        if isinstance(usage, dict):
            add_usage(counts, usage)
        out.append(ResponseDone(
            t, response_id=turn.response_id, status="cancelled" if turn.interrupted else status,
            usage=None if usage is None else Usage(
                tokens={k: v for k, v in counts.items() if isinstance(v, int)}, raw=usage)))

    def _decode(self, ev: Mapping[str, Any]) -> list[AgentEvent]:
        t, out = time.monotonic(), []
        content = ev.get("serverContent", {})
        calls: Any = []
        if "toolCall" in ev:
            envelope = ev["toolCall"]
            calls = envelope.get("functionCalls") if isinstance(envelope, dict) else None
            if not isinstance(calls, list) or not calls:
                calls = [None]
        activity = ev.get("voiceActivity", {})
        parts = content.get("modelTurn", {}).get("parts", [])
        text = content.get("outputTranscription", {}).get("text", "")
        output = bool(parts or calls or text) and not content.get("interrupted")
        if activity.get("type") == "ACTIVITY_END":
            if self._turn is not None and self._turn.interrupted:
                self._missing_usage = True
                self._end_response(t, out, "cancelled")  # the user's speech ended: the cut turn is over
            if output:
                self._start_response(t, out)  # output in the same frame cannot have heard this end
        if activity:
            self._activity(t, activity, out)
        if "inputTranscription" in content:
            out.append(InputTranscript(t, text=content["inputTranscription"].get("text", ""), final=False))
        for call_id in ev.get("toolCallCancellation", {}).get("ids", []):
            call = self._pending.get(call_id)
            if call is not None and call.state != "withdrawn":
                out.append(Notice(t, name="tool_cancelled", data={
                    "call_id": call_id, "response_id": call.response_id, "tool": call.name, "state": call.state}))
                call.state = "withdrawn"
                out.append(ToolCallCancelled(t, call_id=call_id))
        if output:
            self._start_response(t, out)
        turn = self._turn
        if turn is not None and text:
            out.append(OutputTranscript(t, response_id=turn.response_id, text=text, final=False))
        if content.get("interrupted"):
            if turn is not None:
                turn.interrupted = True
            out.append(OutputInterrupted(t, response_id=turn.response_id if turn is not None else None))
        if turn is not None:
            for part in parts:
                if "inlineData" in part:
                    out.append(AudioOut(t, response_id=turn.response_id, pcm=self._pcm(part["inlineData"]),
                                        sample_rate=OUTPUT_RATE))
            if calls and not turn.interrupted:
                out.extend(self._calls(t, turn, calls))
        if content.get("turnComplete"):
            self._end_response(t, out, "completed", ev.get("usageMetadata"))
        return out

    def _activity(self, t: float, activity: Mapping[str, Any], out: list[AgentEvent]) -> None:
        offset = re.fullmatch(r"(\d+(?:\.\d+)?)s", str(activity.get("audioOffset") or ""))
        ms = round(float(offset[1]) * 1000) if offset else None
        if activity.get("type") == "ACTIVITY_START":
            self._n_vad += 1
            self._vad_item = VAD_ITEM_ID.format(n=self._n_vad)
            out.append(SpeechStarted(t, item_id=self._vad_item, audio_ms=ms))
        elif activity.get("type") == "ACTIVITY_END":
            out.append(SpeechStopped(t, item_id=self._vad_item, audio_ms=ms))
            self._vad_item = None

    @staticmethod
    def _pcm(blob: Mapping[str, Any]) -> bytes:
        if blob.get("mimeType") not in OUTPUT_MIMES:
            raise SessionError("Gemini sent unsupported audio format", "infra")
        try:
            pcm = base64.b64decode(blob["data"], validate=True)
        except (binascii.Error, KeyError, ValueError, TypeError):
            raise SessionError("Gemini sent invalid PCM data", "infra") from None
        if len(pcm) % 2:
            raise SessionError("Gemini sent incomplete PCM16 sample", "infra")
        return pcm

    def _calls(self, t: float, turn: _Turn, calls: Sequence[Any]) -> list[AgentEvent]:
        self._n_batches += 1
        batch_id = f"{turn.response_id}/batch{self._n_batches}"
        batch = self._batches[batch_id] = _Batch()
        out: list[AgentEvent] = []
        for raw in calls:
            raw = raw if isinstance(raw, dict) else {}
            call_id, name, args = raw.get("id"), raw.get("name"), raw.get("args", {})
            malformed = not (isinstance(call_id, str) and call_id and isinstance(name, str) and name
                             and isinstance(args, dict))
            # A call without a usable id cannot be addressed by a cancellation, nor answered.
            key: Any = call_id if isinstance(call_id, str) and call_id else object()
            if key in self._pending:
                malformed, key = True, object()
            call = _Call(key, call_id, name, turn.response_id)
            self._pending[key] = call
            self._call_batch[key] = batch_id
            batch.calls.append(call)
            answerable = key == call_id and isinstance(name, str) and bool(name)
            out.append(ToolCallEvent(t, call=ToolCall(
                call_id=call_id, name=name, arguments=json.dumps(args, ensure_ascii=False),
                response_id=turn.response_id, batch_id=batch_id,
                malformed=MALFORMED_CALL if malformed else None, answerable=answerable)))
        return out

    # ------------------------------------------------------------------ client actions
    async def tool_result(self, result: ToolResult, observation: Observation | None = None) -> ToolDelivery:
        """Keep the result until its batch is complete, then send the batch's results in one frame. Returns
        ``"held"`` while the batch is incomplete and ``"withdrawn"`` for a call the server withdrew."""
        call = self._pending.get(result.call_id)
        if call is None:
            return "withdrawn"
        delivery: ToolDelivery = "withdrawn"
        if call.state != "withdrawn":
            call.state = "answered"
            call.response = {"id": call.call_id, "name": call.name,
                             "response": {"text": self.scrub(text_of(result.content))}}
            delivery = "held"
        batch_id = self._call_batch[call.key]
        batch = self._batches[batch_id]
        if any(c.state == "queued" for c in batch.calls):
            return delivery
        responses = [c.response for c in batch.calls if c.state == "answered"]
        del self._batches[batch_id]
        for c in batch.calls:
            self._pending.pop(c.key, None)
            self._call_batch.pop(c.key, None)
        if responses:
            await self._send({"toolResponse": {"functionResponses": responses}})
        return "sent" if delivery == "held" else delivery

    def usage(self) -> Usage:
        """The session's usage so far. ``complete``: every turn reported usage and the session closed
        normally."""
        complete = (self.close_code in (NORMAL_CLOSE, NO_STATUS_CLOSE) and not self._usage_open
                    and not self._missing_usage and self.close_warning is None)
        return Usage(tokens={k: v for k, v in self._usage.items() if isinstance(v, int)}, complete=complete,
                     raw=dict(self._usage))

    async def _close_handshake(self) -> None:
        from aiohttp import WSMsgType

        ws = self._ws
        if ws.closed:
            return
        if self._peer_code is not None:
            await ws.close(code=NORMAL_CLOSE if self._peer_code == NO_STATUS_CLOSE else self._peer_code)
            return
        # close() would consume the peer's reply and discard the frames before it. The close frame is sent
        # separately so that a last usage packet and the reply's reason are read.
        await ws.send_frame(NORMAL_CLOSE.to_bytes(2, "big"), WSMsgType.CLOSE)
        while (data := await self._read_frame("close")) is not None:
            try:
                self._record_frame(data)
            except SessionError as exc:
                self.close_warning = str(exc)

    async def close(self) -> Usage:
        ws = self._ws
        if ws is None:
            if self._http is not None:
                await self._http.close()
            return self.usage()
        try:
            async with asyncio.timeout(CLOSE_TIMEOUT_S):
                await self._close_handshake()
        except Exception as exc:  # a cleanup diagnostic cannot replace the decided outcome
            self.close_warning = self.scrub(f"{type(exc).__name__}: {exc}")
        finally:
            # Release the transport first, so that no second close frame follows the handshake.
            try:
                async with asyncio.timeout(CLOSE_TIMEOUT_S):
                    await self._http.close()
                    await ws.close()
            except Exception as exc:
                self.close_warning = self.scrub(str(exc))
            self._ws = None
        self.close_code = self._peer_code if self._peer_code is not None else ABNORMAL_CLOSE
        self._connection_s = round(time.monotonic() - self._connected_at, 3)
        return self.usage()
