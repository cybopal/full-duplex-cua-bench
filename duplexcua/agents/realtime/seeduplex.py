"""Seeduplex: a duplex speech dialogue over one WebSocket with JSON text frames.

The session is created with a single ``session.create`` (model, instructions, audio formats, voice, tools); the
server answers ``session.created``. There is no session update, no request for a response and no cancel: the
model takes its turns itself and continues by itself after a tool result.

Audio in is 20 ms frames of 16 kHz mono PCM16, in real time from ``session.created`` on, silence included: the
session sends silence itself until the benchmark's first frame. Audio out is 24 kHz PCM16 in
``response.output_audio.delta``; it arrives faster than real time and is never marked complete per item.

Turn taking shows only in the input transcript: ``conversation.item.input_audio_transcription.started`` /
``.completed`` delimit a user turn (reported as speech start and stop, and as input transcript events), and a
response names the turn it answers (``question_id``).

Responses. Text and audio events carry a ``response_id``; a spoken response starts at its first event and ends
at the next ``response.done``, which carries usage and no id. Tool calls carry no response id: they belong to
the oldest spoken response that is open, or form a response of their own (``dcx_callNNN``). A ``response.done``
with no status and without a preceding ``response.output_audio.done`` may be a response the server cut because
the user spoke; whether it was is decided by what is left to play
(:attr:`~duplexcua.api.ResponseDone.interrupted_if_buffered`).

Context. The start observation is appended to the instructions; a text item with the user role is accepted by
the server but not read by the model. Tool results are ``conversation.item.create`` items with the ``tool``
role. Items cannot be deleted, so every observation stays in the conversation.

Failures. :func:`classify_terminal` reads the diagnostic fields of an error event or a failed
``response.done``: an account failure, a rate limit or another provider failure give no result; a refusal or a
content decision is the model's outcome and ends the trial as ``error``.

Model profile fields: ``model``; optional ``endpoint`` (a ``wss://`` URL; default the official one),
``output_voice`` and the authentication fields of :mod:`duplexcua.agents.auth` (default: the bare key in
``X-Api-Key``). The key is read from ``SEED_SPEECH_API_KEY``.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import re
import time
import warnings
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Mapping
from urllib.parse import urlsplit

from ...api import (AgentEvent, AudioEnd, AudioFormat, AudioOut, FrameLog, InputTranscript, ModelError, Observation,
                    OutputTranscript, PlaybackProbe, ProviderError, ResponseDone, ResponseStarted, SessionClosed,
                    SessionConfig, SessionError, SessionInfo, SessionRecord, SpeechStarted, SpeechStopped, ToolCall,
                    ToolCallEvent, ToolDelivery, ToolResult, TrialPolicy, Usage, UsageUpdate, text_of)
from ..auth import PROFILE_FIELDS, auth_headers, key_variable, validate_auth
from ..base import BaseSession
from ..transport import ConnectError, RedirectRefused, WebSocketTransport
from .openai import check_endpoint, token_counts, wire_tool

PROTOCOL = "seeduplex"
OFFICIAL_URL = "wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue"
KEY_ENV = "SEED_SPEECH_API_KEY"
AUTH_DEFAULTS = {"auth_header": "X-Api-Key", "auth_format": "{key}"}
DEFAULT_MODEL, DEFAULT_VOICE = "1.2.6.1", "zh_female_vv_jupiter_bigtts"
INPUT_RATE, FRAME_MS, OUTPUT_RATE = 16000, 20, 24000
SETUP_WAIT_S = 30.0
CLOSE_WAIT_S = 3.0  # at close: longest wait for outstanding usage, and for ``session.closed``
SESSION_AUDIO = {"input": {"format": {"type": "pcm", "rate": INPUT_RATE}},
                 "output": {"format": {"type": "pcm_s16le", "rate": OUTPUT_RATE}, "speed": 0, "loudness": 0}}
EXTENSION = {"asr": {}, "tts": {}, "dialog": {}}
PAGE_SEPARATOR = "\n\n--------\n"  # between the instructions and the start observation
SPOKEN_ID = "dcx_r{n:03d}"  # a spoken response whose events carry no id
CALLS_ID = "dcx_call{n:03d}"  # tool calls that arrive while no spoken response is open
TRANSCRIPT_LAG_S = 0.85  # how long a transcription event trails the audio it is about (measured median)
MALFORMED_CALL = "invalid function call"
MALFORMED_CALL_REPLY = "Invalid function call"
TRANSCRIPT = "conversation.item.input_audio_transcription."
SPOKEN_EVENTS = ("response.output_text.delta", "response.output_text.done", "response.output_audio.started",
                 "response.output_audio.done")
QUOTA_HTTP_STATUSES = (401, 403)
CANCELLED = ("cancelled", "canceled")
KNOWN_STATUSES = (None, "failed", "incomplete", "refused", "completed", *CANCELLED)
BENIGN_CANCEL_REASONS = (["turn_detected"], ["client_cancelled"], ["client_canceled"])
DIAGNOSTIC_CONTAINERS = ("error", "status_details", "reason")
DIAGNOSTIC_FIELDS = ("reason", "type", "code", "status", "status_code", "http_status", "http_status_code", "message",
                     "error", "status_details")
CODE_FIELDS = ("code", "http_status", "http_status_code", "status_code", "status")
THROTTLE = re.compile(r"\brate ?limit|throttl|too many requests|\bqps\b|concurrency limit|http\s*429\b")
ACCOUNT = re.compile(r"\b(401|403|auth)\b|unauthori[sz]ed|forbidden|authenticat|api ?key|permission|quota|balance")
INFRASTRUCTURE = re.compile(r"\b5\d\d\b|server error|internal error|timed? ?out|time limit|"
                            r"(?:session|connection) (?:time|duration|limit|expir|clos|refus)")
REFUSAL = re.compile(r"\brefusal\b|model refused|^refused$|content (?:policy|filter|moderation|blocked)|"
                     r"unsafe content|safety (?:policy|filter|violation)")

INFO = SessionInfo(
    protocol=PROTOCOL, audio_in=AudioFormat(INPUT_RATE, FRAME_MS), audio_out_rate=OUTPUT_RATE,
    turn_detection="transcript", interruption="server", continuation="auto", output_items="per_response",
    output_end="exhaustion", speech_text="with_item", input_timing="sent", observation_edit="none",
    initial_observation_channel="instructions", usage_unit="connection_seconds",
    policy=TrialPolicy(cancel_at_end=False, connection_budget=True, connection_budget_check="response_done",
                       speak_turn_opens_on="response_completed", malformed_call_reply=MALFORMED_CALL_REPLY,
                       quiet_after_tool_result=True))


def validate_profile(profile: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for a model profile this protocol cannot run."""
    allowed = {"protocol", "model", "endpoint", "output_voice", *PROFILE_FIELDS}
    if set(profile) - allowed or "model" not in profile:
        raise ValueError(f"invalid {PROTOCOL} fields. Required: ['model', 'protocol']. Optional: "
                         f"{sorted(allowed - {'model', 'protocol'})}")
    if "endpoint" in profile:
        check_endpoint(profile["endpoint"])
    validate_auth(profile)


def create(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
           playback_probe: PlaybackProbe | None = None, **options: Any) -> "SeeduplexSession":
    """The session for a model profile."""
    return SeeduplexSession(profile, frame_log=frame_log, playback_probe=playback_probe, **options)


def _diagnostics(value: Mapping[str, Any]) -> dict[str, list[str]]:
    """The diagnostic fields of an envelope, nested ones included. Usage and model output never take part in
    the classification."""
    fields: dict[str, list[str]] = {}
    for key, child in value.items():
        if key in DIAGNOSTIC_CONTAINERS and isinstance(child, dict):
            for name, values in _diagnostics(child).items():
                fields.setdefault(name, []).extend(values)
        elif key in DIAGNOSTIC_FIELDS and child is not None:
            fields.setdefault(key, []).append(str(child))
    return fields


def classify_terminal(envelope: Mapping[str, Any], where: str) -> tuple[str | None, dict[str, Any] | None]:
    """What an error event or the ``response`` object of a ``response.done`` means: ``(kind, rate limit)``.

    ``kind`` is None for a round that completed or was cancelled normally, ``"quota"`` for an account failure,
    ``"rate_limit"`` (with the rate-limit details), ``"infra"`` for any other provider failure and ``"model"``
    for a refusal or a content decision. ``where`` is ``"setup"``, ``"error"`` or ``"response.done"``.
    """
    status = envelope.get("status")
    diagnostic = dict(envelope)
    if where == "response.done":
        diagnostic.pop("status", None)
    fields = _diagnostics(diagnostic)
    usage_only = "status" not in envelope and "usage" in envelope
    if where == "response.done" and (status in ("completed", *CANCELLED) or usage_only):
        if not fields and not any(diagnostic.get(k) for k in DIAGNOSTIC_CONTAINERS):
            return None, None
    codes = [v for key in CODE_FIELDS for v in fields.get(key, ())]
    if str(status) in ("401", "403", "429"):
        codes.append(str(status))
    reasons = [v for k, values in fields.items() if k != "message" for v in values]
    structured = " ".join(reasons)
    message = " ".join(fields.get("message", ()))

    def normalized(text: str) -> str:
        return re.sub(r"[_-]+", " ", text.lower())

    if "429" in codes or THROTTLE.search(normalized(structured + " " + message)):
        return "rate_limit", {"where": where, "type": (fields.get("type") or [None])[-1],
                              "code": "429" if "429" in codes else next(iter(codes), None),
                              "message": message or structured, "retry_after_s": None}
    if any(c in ("401", "403") for c in codes):
        return "quota", None
    if where == "response.done" and status not in KNOWN_STATUSES:
        return "infra", None
    for text in (normalized(structured), normalized(message)):
        if INFRASTRUCTURE.search(text):
            return "infra", None
        if ACCOUNT.search(text):
            return "quota", None
        if where != "setup" and REFUSAL.search(text):
            return "model", None
    if where != "setup" and (status == "refused" or "refused" in reasons):
        return "model", None
    if where == "response.done" and status in CANCELLED and not envelope.get("error"):
        if fields.get("reason") in BENIGN_CANCEL_REASONS:
            return None, None
    return "infra", None


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def _scrub(value: Any, key: str | None) -> Any:
    """``value`` with the key removed from every string, object keys included."""
    if isinstance(value, str):
        return value.replace(key, "***") if key else value
    if isinstance(value, dict):
        return {_scrub(k, key): _scrub(v, key) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v, key) for v in value]
    return value


@dataclass
class _Spoken:
    """A spoken response between its first event and its ``response.done``."""

    response_id: str
    question_id: Any
    text: str = ""
    text_done: str | None = None
    audio_done: bool = False
    transcript_sent: bool = False


class SeeduplexSession(BaseSession):
    """A Seeduplex session (module docstring)."""

    info = INFO

    def __init__(self, profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
                 playback_probe: PlaybackProbe | None = None, http_session: Callable[[], Any] | None = None):
        super().__init__(frame_log=frame_log, playback_probe=playback_probe)
        validate_profile({"protocol": PROTOCOL, **profile})
        self.model = profile.get("model", DEFAULT_MODEL)
        self.voice = profile.get("output_voice", DEFAULT_VOICE)
        self.url = profile.get("endpoint", OFFICIAL_URL)
        self._auth = {**AUTH_DEFAULTS, **{k: profile[k] for k in PROFILE_FIELDS if k in profile}}
        self.warnings: list[str] = []
        if self.url != OFFICIAL_URL:
            self.warnings.append(f"endpoint is not the official one ({urlsplit(OFFICIAL_URL).hostname}): the key "
                                 "and the trial's data are sent to it")
        self._http_session = http_session
        self._key: str | None = None
        self.key_env = key_variable(profile, KEY_ENV)
        self._transport: WebSocketTransport | None = None
        self._silence: asyncio.Task | None = None
        self._connected_at: float | None = None
        self._connection_s: float | None = None
        self._session_closed = False
        self._spoken: dict[str, _Spoken] = {}  # every spoken response
        self._open: dict[str, _Spoken] = {}  # those before their response.done, in start order
        self._audio_response: str | None = None  # response of the last output_audio.started: deltas carry no id
        self._n_call_responses = 0
        self._tokens: dict[str, int] = {}
        self._usage_ids: set[Any] = set()
        self._pending_rounds = 0  # server rounds whose usage has not arrived
        self._missing_usage = False
        self._usage_packets = 0
        self.close_error: str | None = None
        self.late_events: list[str] = []  # server events read while closing

    # ------------------------------------------------------------------ helpers
    def secrets(self) -> tuple[str, ...]:
        return (self._key,) if self._key else ()

    def scrub(self, value: Any) -> Any:
        """``value`` without the API key, in strings, lists and mappings."""
        return _scrub(value, self._key)

    def connection_seconds(self) -> float | None:
        if self._connection_s is not None:
            return self._connection_s
        return time.monotonic() - self._connected_at if self._connected_at is not None else None

    async def _send(self, event: Mapping[str, Any]) -> None:
        try:
            await self._transport.send(event)
        except Exception as exc:
            if not _network_error(exc):
                raise
            raise SessionError(self.scrub(f"Seeduplex send failed: {type(exc).__name__}: {exc}"), "infra",
                               where="send") from None

    async def _receive(self) -> dict[str, Any] | None:
        """The next server event, validated, metered and without the key; None when the socket has closed.
        The payload of an audio delta is decoded to bytes."""
        raw = await self._transport.receive()
        if raw is None:
            return None
        if isinstance(raw, bytes):
            raise SessionError("Unexpected Seeduplex binary frame", "infra")
        try:
            ev = json.loads(raw)
        except ValueError:
            ev = None
        if not isinstance(ev, dict) or not isinstance(ev.get("type"), str):
            raise SessionError("Invalid Seeduplex server event", "infra")
        pcm = None
        if ev["type"] == "response.output_audio.delta":
            try:
                pcm = base64.b64decode(ev["delta"], validate=True)
            except (KeyError, ValueError, TypeError):
                raise SessionError("Invalid Seeduplex audio delta", "infra") from None
            if len(pcm) % 2:
                raise SessionError("Incomplete Seeduplex PCM16 sample", "infra")
            ev["delta"] = {"_audio_bytes": len(pcm)}
        ev = self.scrub(ev)
        self.frame_log.write("receive", ev)
        try:
            self._meter(ev)
        except (AttributeError, TypeError, ValueError):
            raise SessionError("Malformed Seeduplex usage packet", "infra") from None
        if ev["type"] == "session.closed":
            self._session_closed = True
        if pcm is not None:
            ev["pcm"] = pcm
        return ev

    def _meter(self, ev: Mapping[str, Any]) -> None:
        """Count usage. One ``response.done`` accounts for a server round, which may hold several tool-only
        continuations."""
        kind = ev["type"]
        if kind == TRANSCRIPT + "started":
            self._pending_rounds += 1
        elif kind == "response.done":
            event_id = ev.get("event_id")
            if event_id is not None:
                if event_id in self._usage_ids:
                    return
                self._usage_ids.add(event_id)
            self._pending_rounds = max(0, self._pending_rounds - 1)
            usage = (ev.get("response") or {}).get("usage") or {}
            if "total_tokens" not in usage:
                self._missing_usage = True
            if usage:
                self._usage_packets += 1
                counts = dict(token_counts(usage))
                for name in ("total_tokens", "input_tokens", "output_tokens"):
                    if name in usage:
                        counts[name] = usage[name]
                counts.update(usage.get("duration_details") or {})
                cached = (usage.get("input_token_details") or {}).get("cached_tokens")
                if cached is not None:
                    counts["cached_tokens"] = cached
                for name, n in counts.items():
                    self._tokens[name] = self._tokens.get(name, 0) + n
        elif kind.startswith("response.") and not self._pending_rounds:
            self._pending_rounds = 1
        elif kind == "error":
            self._missing_usage = True

    def _failure(self, kind: str, limit: Mapping[str, Any] | None, message: str, where: str) -> SessionError:
        details = {"rate_limit": {**limit, "message": self.scrub(limit["message"])}} if limit else None
        return SessionError(self.scrub(message), kind, where=where, details=details)  # type: ignore[arg-type]

    # ------------------------------------------------------------------ setup
    async def start(self, config: SessionConfig) -> SessionRecord:
        for message in self.warnings:
            warnings.warn(message, stacklevel=2)
        self._key = os.environ.get(self.key_env)
        if not self._key:
            raise SessionError(f"{self.key_env} is not set", "quota", where="connect")
        self._transport = WebSocketTransport(self.url, auth_headers(self._auth, self._key), frame_log=self.frame_log,
                                             http_session=self._http_session, refuse_redirects=True)
        try:
            await asyncio.wait_for(self._transport.connect(), SETUP_WAIT_S)
        except RedirectRefused:
            raise SessionError("Seeduplex refused a WebSocket redirect", "infra", where="connect") from None
        except (ConnectError, asyncio.TimeoutError) as exc:
            status = getattr(exc, "status", None)
            message = self.scrub(f"Seeduplex connect failed: {type(exc).__name__}: {exc}")
            kind = "quota" if status in QUOTA_HTTP_STATUSES else "rate_limit" if status == 429 else "infra"
            details = {"rate_limit": {"where": "handshake", "type": "http", "code": 429, "message": message,
                                      "retry_after_s": None}} if status == 429 else None
            raise SessionError(message, kind, where="connect", status=status, details=details) from None
        self._connected_at = time.monotonic()
        try:
            return await asyncio.wait_for(self._configure(config), SETUP_WAIT_S)
        except asyncio.TimeoutError:
            await self.close()
            raise SessionError("Seeduplex session setup timed out", "infra", where="setup") from None
        except SessionError:
            await self.close()  # the session exists on the server: end it
            raise

    async def _configure(self, config: SessionConfig) -> SessionRecord:
        base = self.scrub(config.instructions)
        page = (self.scrub(text_of(config.initial_observation.content))
                if config.initial_observation is not None else None)
        instructions = base if page is None else base + PAGE_SEPARATOR + page
        tools = [wire_tool(t) for t in config.tools]
        audio = {"input": SESSION_AUDIO["input"], "output": {**SESSION_AUDIO["output"], "voice": self.voice}}
        session = {"model": self.model, "instructions": instructions, "audio": audio, "tools": tools}
        await self._send(self.scrub({"type": "session.create", "session": session, "extension": EXTENSION}))
        created = await self._expect_created()
        self._silence = asyncio.create_task(self._send_silence())
        return SessionRecord(
            model=self.model, voice=self.voice, endpoint=self.url,
            session_echo={"id": (created.get("session") or {}).get("id"), "audio": audio, "extension": EXTENSION},
            tools=tuple(t["name"] for t in tools),
            notes={"start_observation_channel": "instructions", "instructions_sha1": _digest(base),
                   "start_observation_sha1": _digest(page) if page is not None else None,
                   "session_instructions_sha1": _digest(instructions), "warnings": list(self.warnings)})

    async def _expect_created(self) -> dict[str, Any]:
        while (ev := await self._receive()) is not None:
            if ev["type"] == "error":
                kind, limit = classify_terminal(ev, "setup")
                raise self._failure(kind, limit, f"Seeduplex setup error: {json.dumps(ev, ensure_ascii=False)}",
                                    "setup")
            if ev["type"] == "session.closed":
                raise SessionError("Seeduplex session closed during setup", "infra", where="setup")
            if ev["type"] == "session.created":
                return ev
        raise SessionError(f"Seeduplex WebSocket closed during setup ({self.scrub(self._transport.closed or '')})",
                           "infra", where="setup")

    # ------------------------------------------------------------------ audio in
    async def _send_silence(self) -> None:
        """Silence frames in real time, until the first frame of the benchmark."""
        frame = base64.b64encode(bytes(2 * INPUT_RATE * FRAME_MS // 1000)).decode()
        due = time.monotonic()
        while True:
            await self._send({"type": "input_audio_buffer.append", "audio": frame})
            due += FRAME_MS / 1000
            await asyncio.sleep(max(0.0, due - time.monotonic()))

    async def _stop_silence(self) -> None:
        task, self._silence = self._silence, None
        if task is None or task.cancelled():
            return
        if task.done():
            task.result()  # a refused send before the trial began is a failure of the session
        else:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def send_audio(self, frame: bytes) -> None:
        if self._silence is not None:
            await self._stop_silence()
        await self._send({"type": "input_audio_buffer.append", "audio": base64.b64encode(frame).decode()})

    # ------------------------------------------------------------------ events
    async def events(self) -> AsyncIterator[AgentEvent]:
        while (ev := await self._receive()) is not None:
            for out in self._decode(ev):
                yield out
        yield SessionClosed(time.monotonic(), reason=self.scrub(self._transport.closed or ""), by="server")

    def _response(self, t: float, response_id: str | None, question_id: Any,
                  out: list[AgentEvent]) -> _Spoken:
        """The spoken response ``response_id`` (None: a new id); it starts at its first event."""
        if response_id is None:
            response_id = SPOKEN_ID.format(n=len(self._spoken) + 1)
        if response_id in self._spoken:
            return self._spoken[response_id]
        r = self._spoken[response_id] = self._open[response_id] = _Spoken(response_id, question_id)
        out.append(ResponseStarted(t, response_id=response_id, requested=False))
        if question_id is not None:
            out.append(SpeechStopped(t, item_id=question_id))  # the server took the turn
        return r

    def _transcript(self, t: float, r: _Spoken, out: list[AgentEvent]) -> None:
        """The final transcript of a spoken response, once it has a text."""
        text = r.text_done if r.text_done is not None else r.text
        if r.transcript_sent or not text:
            return
        r.transcript_sent = True
        out.append(OutputTranscript(t, response_id=r.response_id, text=text, final=True))

    def _decode(self, ev: Mapping[str, Any]) -> list[AgentEvent]:
        kind, t = ev["type"], time.monotonic()
        out: list[AgentEvent] = []
        if kind == TRANSCRIPT + "started":
            out += [SpeechStarted(t, item_id=ev.get("item_id")),
                    InputTranscript(t, item_id=ev.get("item_id"), final=False,
                                    extra={"turn": "started", "lag_s": TRANSCRIPT_LAG_S})]
        elif kind == TRANSCRIPT + "completed":
            out += [SpeechStopped(t, item_id=ev.get("item_id")),
                    InputTranscript(t, item_id=ev.get("item_id"), text=ev.get("text") or "", final=True,
                                    extra={"turn": "completed", "lag_s": TRANSCRIPT_LAG_S})]
        elif kind in SPOKEN_EVENTS:
            r = self._response(t, ev.get("response_id"), ev.get("question_id"), out)
            if kind == "response.output_text.delta":
                r.text += ev.get("delta") or ""
                out.append(OutputTranscript(t, response_id=r.response_id, text=ev.get("delta") or "", final=False))
            elif kind == "response.output_text.done":
                r.text_done = ev.get("text")
                if r.audio_done:
                    self._transcript(t, r, out)
            elif kind == "response.output_audio.started":
                self._audio_response = r.response_id
            else:
                r.audio_done = True
                out.append(AudioEnd(t, response_id=r.response_id))
                if r.text_done is not None:
                    self._transcript(t, r, out)
        elif kind == "response.output_audio.delta":
            response_id = self._audio_response if self._audio_response is not None else next(iter(self._open), None)
            r = self._spoken.get(response_id) or self._response(t, response_id, None, out)
            if ev["pcm"]:
                out.append(AudioOut(t, response_id=r.response_id, pcm=ev["pcm"], sample_rate=OUTPUT_RATE))
        elif kind == "response.function_call_arguments.done":
            self._calls(t, ev, out)
        elif kind == "response.done":
            self._response_done(t, ev.get("response") or {}, out)
        elif kind == "session.closed":
            self._missing_usage = True
            raise SessionError("Seeduplex session closed before the trial ended", "infra")
        elif kind == "error":
            out.append(self._terminal(t, ev, kind, attach=True))
        return out

    def _terminal(self, t: float, envelope: Mapping[str, Any], where: str, *, attach: bool) -> ProviderError:
        """The error event for a terminal envelope. ``attach``: it carries the outcome itself (no response
        end follows that could)."""
        kind, limit = classify_terminal(envelope, where)
        details = {k: v for k, v in envelope.items() if k not in ("usage", "pcm")}
        err = envelope.get("error", envelope)
        if not isinstance(err, dict):
            err = {"message": str(err)}
        data = {"where": where, "outcome": _OUTCOME_NAMES[kind], "status": envelope.get("status", err.get("status")),
                "details": details, "error_type": err.get("type"), "code": err.get("code"),
                "message": err.get("message"), "param": err.get("param"),
                "event_id": envelope.get("event_id", err.get("event_id"))}
        failure, error = self._outcome(kind, limit, details, where)
        return ProviderError(t, data=data, failure=failure if attach else None, error=error if attach else None)

    def _outcome(self, kind: str, limit: Mapping[str, Any] | None, details: Mapping[str, Any],
                 where: str) -> tuple[SessionError | None, ModelError | None]:
        if kind == "model":
            return None, ModelError("refusal", json.dumps(details, ensure_ascii=False))
        return self._failure(kind, limit, f"Seeduplex {where}: {json.dumps(details, ensure_ascii=False)}",
                             "response" if where == "response.done" else "receive"), None

    def _calls(self, t: float, ev: Mapping[str, Any], out: list[AgentEvent]) -> None:
        items = ev.get("items") or [ev]
        if not isinstance(items, list):
            items = [{}]
        items = [c if isinstance(c, dict) else {} for c in items]
        response_id = next(iter(self._open), None)
        own = response_id is None  # no spoken response is open: the calls are a response of their own
        if own:
            self._n_call_responses += 1
            response_id = CALLS_ID.format(n=self._n_call_responses)
            out.append(ResponseStarted(t, response_id=response_id, requested=False, kind="tools"))
        for c in items:
            out.append(ToolCallEvent(t, call=self._call(c, response_id)))
        if own:
            out.append(ResponseDone(t, response_id=response_id, status="completed"))

    def _call(self, c: Mapping[str, Any], response_id: str) -> ToolCall:
        call_id, name, arguments = c.get("call_id"), c.get("name"), c.get("arguments", "{}")
        try:
            parsed = json.loads(arguments)
        except (ValueError, TypeError):
            parsed = None
        has_id = isinstance(call_id, str) and bool(call_id)
        if not (has_id and isinstance(name, str) and name and isinstance(parsed, dict)):
            return ToolCall(call_id=call_id, name=name, arguments=arguments, response_id=response_id,
                            malformed=MALFORMED_CALL, answerable=has_id)
        return ToolCall(call_id=call_id, name=name, arguments=arguments, response_id=response_id)

    def _response_done(self, t: float, resp: Mapping[str, Any], out: list[AgentEvent]) -> None:
        kind, limit = classify_terminal(resp, "response.done")
        failed = kind is not None
        usage = resp.get("usage") or {}
        response_id = next(iter(self._open), None)
        if failed:
            out.append(self._terminal(t, resp, "response.done", attach=response_id is None))
        if response_id is None:  # a calls-only round, or after a cut
            out.append(UsageUpdate(t, usage=Usage(tokens=token_counts(usage), raw=usage)))
            return
        r = self._open.pop(response_id)
        status = "cancelled" if resp.get("status") in CANCELLED else "completed"
        failure = error = None
        if failed:
            status = resp.get("status", "failed")
            failure, error = self._outcome(kind, limit, {k: v for k, v in resp.items() if k != "usage"},
                                           "response.done")
        out.append(ResponseDone(
            t, response_id=response_id, status=status, usage=Usage(tokens=token_counts(usage), raw=usage),
            error=error, failure=failure,
            interrupted_if_buffered=not failed and not resp.get("status") and not r.audio_done))
        self._transcript(t, r, out)

    # ------------------------------------------------------------------ client actions
    async def tool_result(self, result: ToolResult, observation: Observation | None = None) -> ToolDelivery:
        output = self.scrub(text_of(result.content))
        await self._send({"type": "conversation.item.create", "items": [
            {"call_id": result.call_id, "role": "tool", "content": [{"type": "input_text", "text": output}]}]})
        return "sent"

    # ------------------------------------------------------------------ close
    def usage(self) -> Usage:
        """The usage counted so far. ``complete``: every round reported its usage and the session closed
        cleanly."""
        complete = bool(self._usage_packets and self._session_closed and not self._missing_usage
                        and self._pending_rounds == 0 and self.close_error is None)
        return Usage(tokens=dict(self._tokens), complete=complete,
                     seconds={"connection": self._connection_s} if self._connection_s is not None else {})

    async def _read_late(self, wait_for_usage: bool) -> None:
        while not self._session_closed and (not wait_for_usage or self._pending_rounds):
            ev = await self._receive()
            if ev is None:
                break
            self.late_events.append(ev["type"])

    async def _drain(self) -> None:
        if self._session_closed or self._transport.closed is not None:
            return
        if self._pending_rounds:  # closing at once can lose the last round's usage
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._read_late(wait_for_usage=True), CLOSE_WAIT_S)
        if not self._session_closed and self._transport.closed is None:
            await self._send({"type": "session.close"})
            await self._read_late(wait_for_usage=False)

    async def close(self) -> Usage:
        """Wait for outstanding usage, close the session (``session.close`` / ``session.closed``) and the
        socket, each within its bound, and return the usage."""
        if self._transport is None or self._connection_s is not None:
            return self.usage()
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await self._stop_silence()
            await asyncio.wait_for(self._drain(), 2 * CLOSE_WAIT_S)
        except Exception as exc:  # noqa: BLE001 (the outcome is decided: a failed close costs only usage)
            self.close_error = self.scrub(f"{type(exc).__name__}: {exc}")
        finally:
            try:
                await asyncio.wait_for(self._transport.close(), CLOSE_WAIT_S)
            except Exception as exc:  # noqa: BLE001
                self.close_error = self.scrub(f"{type(exc).__name__}: {exc}")
            if self._connected_at is not None:
                self._connection_s = round(time.monotonic() - self._connected_at, 3)
        return self.usage()


_OUTCOME_NAMES = {"quota": "quota_exhausted", "rate_limit": "invalid", "infra": "invalid", "model": "error"}


def _network_error(exc: BaseException) -> bool:
    import aiohttp

    return isinstance(exc, (aiohttp.ClientError, ConnectionError, TimeoutError))
