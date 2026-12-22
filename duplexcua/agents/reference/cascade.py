"""Cascaded voice agent: voice activity detection, speech recognition, a text model with tools, speech synthesis.

The session finds the user's turns itself (Silero VAD on the 16 kHz input), has each one transcribed, keeps the
conversation as chat messages and asks an OpenAI-compatible chat server for every response. A reply is spoken
sentence by sentence by one background worker, so a response ends when the model has answered and its speech
follows; the next response may start meanwhile.

Turns. A response follows every end of a user turn, also when nothing was transcribed. After tool results the
benchmark asks for the next response (``request_response``). User speech interrupts: playback stops, the reply
that was playing keeps only the text that was heard, replies not yet spoken are dropped, the request in flight
is discarded. Tool calls already issued run to their end.

Context. The start page is the first user message. Only the newest observation is sent in full; older tool
results are folded when a request is built (:class:`~duplexcua.api.ObservationPolicy`). A message that
would follow a tool call still running is preceded by a placeholder result, which the real result later
replaces, so a call is always followed by its result.

Speech backlog. A reply waiting for synthesis that only narrates (its response was requested after tool results
and issued tool calls) is dropped when a newer reply arrives; answers to the user and replies without calls are
never dropped this way.

Model profile fields: ``model``, ``endpoint`` (chat-completions base URL), ``asr_url``; optional ``tts_url``
(default: ``asr_url``), ``auth`` (``none`` or ``bearer``: whether the chat server gets the key of
``DUPLEXCUA_MODEL_API_KEY``), ``auth_header``, ``auth_format``, ``headers``, ``enable_thinking``. The wire
contract of the three servers is in ``docs/protocols/cascade.md``.
"""
from __future__ import annotations

import asyncio
import base64
import os
import re
import time
import uuid
import warnings
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Mapping, Sequence
from urllib.parse import urlsplit

import numpy as np

from duplexcua.audio.player import played_text

from ...api import (AgentEvent, AudioEnd, AudioFormat, AudioOut, FrameLog, HeardAudio, InputTranscript, ModelError,
                    Notice, Observation, OutputTranscript, PlaybackProbe, ResponseDone, ResponseStarted,
                    SessionClosed, SessionConfig, SessionError, SessionInfo, SessionRecord, SpeechStarted,
                    SpeechStopped, ToolCall, ToolCallEvent, ToolDelivery, ToolResult, ToolSpec, TrialPolicy, Usage,
                    text_of)
from ..auth import PROFILE_FIELDS as AUTH_FIELDS
from ..auth import auth_headers, key_variable, validate_auth
from ..base import BaseSession
from .speech.clients import ChatClient, HTTPError, JsonHttp, SpeechClient
from .speech.text import speakable, speech_chunks, speech_language
from .speech.vad import Probability, SileroProbability, StreamVAD, VadParams

PROTOCOL = "cascade"
SAMPLE_RATE = 16000  # input: PCM16 mono
FRAME_MS = 100
OUT_RATE = 24000  # the rate playback is counted at; synthesised audio keeps its own rate
KEY_ENV = "DUPLEXCUA_MODEL_API_KEY"
TEMPERATURE, MAX_TOKENS = 0.0, 1024
CANCEL_WAIT_S = 3.0  # longest wait, at the end, for the synthesiser to confirm a cancellation
FINISH_SPEECH_WAIT_S = 120.0
# A chat request refused with HTTP 400 for this reason is the model's outcome (the conversation outgrew the
# context); any other 400 is a defect of the request or of the deployment.
CONTEXT_LIMIT = re.compile(r"context length|maximum model length|max_model_len", re.I)
ERROR_CHARS = 500
INPUT_ITEM_ID = "u{n:03d}"
RESPONSE_ID = "resp{n:03d}"
RESPONSE_ID_PREFIX = "resp"
REPLY_ID = "a{n}"
CHUNK_ID = "{reply}_{k:02d}"
ASR_LANGUAGES = {"en": "English", "zh": "Chinese"}
PROFILE_FIELDS = frozenset({"protocol", "model", "endpoint", "asr_url", "tts_url", "auth", "enable_thinking"})
REQUIRED_FIELDS = ("model", "endpoint", "asr_url")

POLICY = TrialPolicy(finish_speech_wait_s=FINISH_SPEECH_WAIT_S, finish_input_rule="committed")
INFO = SessionInfo(
    protocol=PROTOCOL, audio_in=AudioFormat(SAMPLE_RATE, FRAME_MS), audio_out_rate=OUT_RATE,
    turn_detection="client", interruption="internal", continuation="explicit", output_items="chunks",
    output_end="item_done", speech_text="with_item", observation_edit="fold", initial_observation_channel="item",
    usage_unit="tokens", policy=POLICY)


def validate_profile(profile: Mapping[str, Any], *, protocol: str = PROTOCOL,
                     extra_fields: frozenset[str] = frozenset()) -> None:
    """Raise ``ValueError`` for a model profile this protocol cannot run."""
    allowed = PROFILE_FIELDS | AUTH_FIELDS | extra_fields
    if set(profile) - allowed or any(name not in profile for name in REQUIRED_FIELDS):
        raise ValueError(f"invalid {protocol} fields. Required: {sorted((*REQUIRED_FIELDS, 'protocol'))}. "
                         f"Optional: {sorted(allowed - set(REQUIRED_FIELDS) - {'protocol'})}")
    if profile.get("auth", "none") not in ("none", "bearer"):
        raise ValueError("chat auth must be none or bearer")
    if "api_key_env" in profile and profile.get("auth", "none") != "bearer":
        raise ValueError("api_key_env names a key, but no key is sent unless auth is bearer")
    if not isinstance(profile.get("enable_thinking", False), (bool, type(None))):
        raise ValueError("enable_thinking must be true, false or null")
    for name in ("endpoint", "asr_url", "tts_url"):
        if name in profile:
            check_url(profile[name])
    validate_auth(profile)


def check_url(url: str) -> None:
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or re.search(r"[\s\\?#{}\x00-\x1f\x7f]", url)):
        raise ValueError("expected an http or https URL without credentials, query or fragment")


def create(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
           playback_probe: PlaybackProbe | None = None, **options: Any) -> "CascadeSession":
    """The session for a model profile."""
    return CascadeSession(profile, frame_log=frame_log, playback_probe=playback_probe, **options)


def wire_tool(spec: ToolSpec) -> dict[str, Any]:
    """A tool as a chat-completions request takes it."""
    return {"type": "function", "function": {"name": spec.name, "description": spec.description,
                                             "parameters": dict(spec.parameters)}}


@dataclass
class _Reply:
    """The spoken reply of one response. ``parts`` are ``(text, samples)`` of the chunks synthesised so far,
    ``fed`` the chunk items handed to playback."""

    reply_id: str
    response_id: str
    message: dict[str, Any]
    content: str
    narration: bool
    queued_t: float | None = None
    parts: list[tuple[str, int]] = field(default_factory=list)
    fed: dict[str, int] = field(default_factory=dict)  # chunk item id -> samples
    transcript: str = ""
    done: bool = False
    status: str | None = None


class CascadeSession(BaseSession):
    """One cascaded session (module docstring).

    ``http``: factory of the HTTP client session. ``vad_probability``: factory of the speech-probability
    function (default: Silero). ``clock``: a monotonic clock in seconds.
    """

    info = INFO
    enable_thinking_default: bool | None = False

    def __init__(self, profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
                 playback_probe: PlaybackProbe | None = None, http: Callable[[], Any] | None = None,
                 vad_probability: Callable[[], Probability] | None = None, vad: VadParams = VadParams(),
                 clock: Callable[[], float] = time.monotonic):
        super().__init__(frame_log=frame_log, playback_probe=playback_probe)
        self.profile = dict(profile)
        self.model = profile["model"]
        self.vad_params, self._vad_probability, self._clock = vad, vad_probability, clock
        self.key_env = key_variable(profile, KEY_ENV) if profile.get("auth", "none") == "bearer" else None
        self._key = os.environ.get(self.key_env) if self.key_env else None
        self._http = JsonHttp(http=http, frame_log=self.frame_log, scrub=self.scrub if self._key else None)
        self._chat = ChatClient(self._http, profile["endpoint"], self.model, auth_headers(profile, self._key))
        self._speech = SpeechClient(self._http, profile["asr_url"], profile.get("tts_url", profile["asr_url"]))
        thinking = profile.get("enable_thinking", self.enable_thinking_default)
        self.sampling: dict[str, Any] = {"temperature": TEMPERATURE, "max_tokens": MAX_TOKENS}
        if thinking is not None:
            self.sampling["chat_template_kwargs"] = {"enable_thinking": thinking}
        self._config: SessionConfig | None = None
        self._tools: list[dict[str, Any]] = []
        self._history: list[dict[str, Any]] = []
        self._page_message: dict[str, Any] | None = None
        self._vad: StreamVAD | None = None
        self._stream = bytearray()  # all input audio so far
        self._segment: dict[str, Any] | None = None  # the speech segment in progress
        self._n_segments = 0
        self._committing: list[tuple[int, int]] = []  # segments whose turn is not in the context yet
        self._commit_lock = asyncio.Lock()
        self._audio_arrived = asyncio.Event()
        self._want_turn = False  # a user turn ended that no response has followed yet
        self._active: str | None = None
        self._task: asyncio.Task | None = None
        self._n_responses = 0
        self._replies: dict[str, _Reply] = {}
        self._backlog: list[_Reply] = []  # replies waiting for synthesis
        self._backlog_ready = asyncio.Event()
        self._speaking: _Reply | None = None
        self._worker: asyncio.Task | None = None
        self._open_calls: dict[str, dict[str, Any]] = {}  # call id -> {"name", "placeholder"}
        self._background: set[asyncio.Task] = set()
        self._cancels: set[asyncio.Task] = set()
        self._outbox: deque[AgentEvent | BaseException] = deque()
        self._outbox_ready = asyncio.Event()
        self._stopped = False
        self._group = uuid.uuid4().hex  # synthesis groups are unique per session: the server remembers cancels
        self._tokens: dict[str, int] = {}
        self._language = "Chinese"

    # ------------------------------------------------------------------ helpers
    def secrets(self) -> tuple[str, ...]:
        return (self._key,) if self._key else ()

    def scrub(self, text: str) -> str:
        """``text`` without the API key."""
        return text.replace(self._key, "***") if self._key else text

    def _emit(self, event: AgentEvent | BaseException) -> None:
        self._outbox.append(event)
        self._outbox_ready.set()

    def _spawn(self, work) -> asyncio.Task:
        task = asyncio.create_task(work)
        self._background.add(task)
        task.add_done_callback(self._background_done)
        return task

    def _background_done(self, task: asyncio.Task) -> None:
        """A background task's exception (recogniser, synthesiser) ends the session."""
        self._background.discard(task)
        if not task.cancelled() and task.exception() is not None and not self._stopped:
            self._emit(task.exception())

    @property
    def _user_speaking(self) -> bool:
        """The user's turn: speech in progress, or a turn that is not in the context yet."""
        return (self._vad is not None and self._vad.speaking) or bool(self._committing)

    # ------------------------------------------------------------------ setup
    async def start(self, config: SessionConfig) -> SessionRecord:
        if self.key_env and not self._key:
            raise SessionError(f"{self.key_env} is not set", "quota", where="connect")
        self._config = config
        self._language = ASR_LANGUAGES.get(config.language, "Chinese")
        self._tools = [wire_tool(t) for t in config.tools]
        notes: dict[str, Any] = {"pipeline": "vad -> asr -> llm -> tts", "sampling": self.sampling,
                                 "vad": dict(vars(self.vad_params))}
        asr, tts = await self._speech.info()
        notes.update(asr=asr, tts=tts)
        models = await self._chat.models()
        served = next((m for m in models if m.get("id") == self.model), None)
        if served is None:
            text = f"{self._chat.base_url} does not list model {self.model!r}"
            warnings.warn(text, stacklevel=2)
            notes["warnings"] = [text]
        else:
            notes["served"] = {k: served.get(k) for k in ("id", "root", "max_model_len", "owned_by")}
        if self._vad_probability is None:
            probability = SileroProbability()
            notes["vad"]["model"] = probability.path
        else:
            probability = self._vad_probability()
        self._vad = StreamVAD(probability, self.vad_params)
        self._history = [{"role": "system", "content": config.instructions}]
        if config.initial_observation is not None:
            self._page_message = {"role": "user", "content": text_of(config.initial_observation.content)}
            self._history.append(self._page_message)
        self._worker = self._spawn(self._speech_worker())
        return SessionRecord(model=self.model, voice=(tts.get("tts") or {}).get("voice_ref"),
                             endpoint=self._chat.base_url, tools=tuple(t["function"]["name"] for t in self._tools),
                             notes=notes)

    # ------------------------------------------------------------------ events
    async def events(self) -> AsyncIterator[AgentEvent]:
        while True:
            while not self._outbox:
                self._outbox_ready.clear()
                await self._outbox_ready.wait()
            event = self._outbox.popleft()
            if isinstance(event, BaseException):
                raise event
            if isinstance(event, AudioOut) and event.pcm:
                self._replies[event.response_id].fed[event.item_id] = _samples(event)
            yield event
            if isinstance(event, SessionClosed):
                return

    # ------------------------------------------------------------------ audio in
    async def send_audio(self, frame: bytes) -> None:
        self._stream += frame
        samples = np.frombuffer(frame, dtype="<i2").astype(np.float32) / 32767
        found = self._vad.feed(samples)
        self._audio_arrived.set()
        for kind, position in found:
            if kind == "start":
                self._speech_started(position)
            else:
                self._speech_stopped(position)

    def _speech_started(self, position: int) -> None:
        self._n_segments += 1
        self._segment = {"item_id": INPUT_ITEM_ID.format(n=self._n_segments), "start": position}
        self._emit(SpeechStarted(self._clock(), item_id=self._segment["item_id"],
                                 audio_ms=position * 1000 // SAMPLE_RATE))
        self._interrupt()

    def _speech_stopped(self, position: int) -> None:
        segment, self._segment = self._segment, None
        self._emit(SpeechStopped(self._clock(), item_id=segment["item_id"], audio_ms=position * 1000 // SAMPLE_RATE,
                                 commit_pending=True))
        span = (segment["start"], position)
        self._committing.append(span)
        self._spawn(self._commit(segment, position, self._vad.pos, span))

    async def _end_of_turn(self, end: int) -> None:
        """Wait until the input stream is ``endpointing_s`` past the end of the speech."""
        needed = (end + round(self.vad_params.endpointing_s * SAMPLE_RATE)) * 2
        while len(self._stream) < needed:
            self._audio_arrived.clear()
            await self._audio_arrived.wait()

    def _turn_audio(self, segment: Mapping[str, Any], upto: int) -> bytes:
        """The audio of a turn: from ``prefix_pad_s`` before its first speech window to its detection."""
        lo = max(0, segment["start"] - round(self.vad_params.prefix_pad_s * SAMPLE_RATE))
        return bytes(self._stream[2 * lo:2 * upto])

    async def _commit(self, segment: Mapping[str, Any], end: int, upto: int, span: tuple[int, int]) -> None:
        """One user turn into the context, in turn order; a response follows it."""
        try:
            async with self._commit_lock:
                await self._end_of_turn(end)
                audio = self._turn_audio(segment, upto)
                placeholders = await self._commit_turn(segment, end, audio)
                self._want_turn = True
        finally:
            self._committing.remove(span)
        self._after_commit(segment, end, audio, placeholders)
        self._respond_to_turn()

    async def _commit_turn(self, segment: Mapping[str, Any], end: int, audio: bytes) -> int:
        """Transcribe the turn; a non-empty transcript becomes a user message. Returns the number of
        placeholder results added before it."""
        row = await self._transcribe(segment, end, audio)
        text = row["text"]
        placeholders = self._placeholders() if text else 0
        if text:
            self._history.append({"role": "user", "content": text})
        self._emit(InputTranscript(self._clock(), item_id=segment["item_id"], text=text, final=True,
                                   start_ms=row["audio_start_ms"], end_ms=row["audio_end_ms"], committed=True,
                                   extra={**row["extra"], "placeholders": placeholders}))
        return placeholders

    async def _transcribe(self, segment: Mapping[str, Any], end: int, audio: bytes) -> dict[str, Any]:
        t0 = self._clock()
        answer = await self._speech.transcribe(audio, SAMPLE_RATE, self._language)
        return {"text": (answer.get("text") or "").strip(),
                "audio_start_ms": segment["start"] * 1000 // SAMPLE_RATE, "audio_end_ms": end * 1000 // SAMPLE_RATE,
                "extra": {"language": self._language, "asr_language": answer.get("language"),
                          "audio_s": round(len(audio) / 2 / SAMPLE_RATE, 3),
                          "latency_s": round(self._clock() - t0, 3), "compute_s": answer.get("compute_s"),
                          "queue_s": answer.get("queue_s")}}

    def _after_commit(self, segment: Mapping[str, Any], end: int, audio: bytes, placeholders: int) -> None:
        """Hook: the turn is in the context."""

    # ------------------------------------------------------------------ interruption
    def _interrupt(self) -> None:
        """User speech began: stop playback, keep in the context only what was heard, drop the replies not yet
        spoken and discard the request in flight."""
        heard: Sequence[HeardAudio] = self.playback_probe() if self.playback_probe else ()
        self._outbox = deque(e for e in self._outbox if not isinstance(e, (AudioOut, AudioEnd)))
        touched: dict[str, _Reply] = {}
        for item in heard:
            reply = self._replies.get(item.response_id)
            if reply is not None:
                touched[reply.reply_id] = reply
        if self._task is not None:
            self._cancel_request("turn_detected")
        speaking = self._stop_speaking()
        if speaking is not None:
            touched[speaking.reply_id] = speaking
        for reply in touched.values():
            self._cut(reply, heard)
            self._finish_reply(reply)
        waiting, self._backlog = self._backlog, []
        for reply in waiting:
            self._cut(reply, ())
            self._drop(reply, "incomplete")

    def _cut(self, reply: _Reply, heard: Sequence[HeardAudio]) -> None:
        """The reply's message keeps the text heard; one with neither text nor calls leaves the context."""
        unfinished = {h.item_id: h.played_ms * OUT_RATE / 1000 if h.started else 0.0 for h in heard}
        played = sum(unfinished.get(item_id, n) for item_id, n in reply.fed.items())
        message = reply.message
        message["content"] = played_text(reply.parts, played)
        if not message["content"] and not message.get("tool_calls") and message in self._history:
            self._history.remove(message)

    def _finish_reply(self, reply: _Reply, status: str = "incomplete") -> None:
        """The reply's text is final: synthesised in full, or cut short."""
        if reply.done:
            return
        reply.done, reply.status = True, status
        self._emit(OutputTranscript(self._clock(), response_id=reply.response_id, item_id=reply.reply_id,
                                    text=reply.transcript, final=True, status=status))

    def _drop(self, reply: _Reply, status: str) -> None:
        """A reply dropped before its synthesis began: reported with the text it would have said."""
        reply.done, reply.status = True, status
        self._emit(OutputTranscript(self._clock(), response_id=reply.response_id, item_id=reply.reply_id,
                                    text=reply.content, final=True, status=status))

    def _cancel_request(self, reason: str) -> None:
        response_id, task = self._active, self._task
        self._task = None
        task.cancel()
        self._end_response(response_id, "cancelled", {"type": "cancelled", "reason": reason})

    def _stop_speaking(self) -> _Reply | None:
        """The reply being synthesised, with its synthesis cancelled on the server; None when there is none."""
        reply = self._speaking
        if reply is None or reply.done:
            return None
        task = self._spawn(self._cancel_synthesis(reply.response_id))
        self._cancels.add(task)
        task.add_done_callback(self._cancels.discard)
        return reply

    async def _cancel_synthesis(self, response_id: str) -> None:
        answer = await self._speech.cancel(f"{self._group}/{response_id}")
        self._emit(Notice(self._clock(), name="tts_cancel", data={
            "response_id": response_id, **{k: v for k, v in answer.items() if k != "group"}}))

    # ------------------------------------------------------------------ responses
    def _respond_to_turn(self) -> None:
        if self._want_turn and self._active is None and not self._user_speaking and not self._stopped:
            self._start_response(requested=False)

    async def request_response(self) -> None:
        if self._active is None and not self._user_speaking and not self._stopped:
            self._start_response(requested=not self._want_turn)

    def _start_response(self, requested: bool) -> None:
        self._want_turn = False
        self._placeholders()  # no request ends with a call still running
        self._n_responses += 1
        response_id = RESPONSE_ID.format(n=self._n_responses)
        self._emit(ResponseStarted(self._clock(), response_id=response_id, requested=requested))
        self._active = response_id
        self._task = self._spawn(self._respond(response_id, requested))

    def request_messages(self) -> list[dict[str, Any]]:
        """The conversation as it is sent: once a tool result carries an observation the start page is left out
        and every older observation is folded."""
        policy = self._config.observations
        carrying = [i for i, m in enumerate(self._history)
                    if m["role"] == "tool" and policy.marker in (m["content"] or "")]
        folded = set(carrying[:-policy.keep]) if policy.keep else set(carrying)
        out = []
        for i, message in enumerate(self._history):
            if carrying and policy.drop_initial and message is self._page_message:
                continue
            message = dict(message)
            if i in folded:
                message["content"] = message["content"].split(policy.marker)[0].rstrip() + "\n" + policy.folded_text
            out.append(message)
        return out

    async def _complete(self) -> dict[str, Any]:
        return await self._chat.complete(self.request_messages(), self._tools, self.sampling)

    async def _respond(self, response_id: str, requested: bool) -> None:
        t0 = self._clock()
        try:
            answer = await self._complete()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._task = None
            refused = isinstance(exc, HTTPError) and exc.status == 400
            failure: BaseException | None = None
            if refused and not CONTEXT_LIMIT.search(str(exc)):
                failure = SessionError(str(exc), "client", where="response", status=400)
            elif not refused:
                failure = exc
            self._end_response(response_id, "failed",
                               {"type": "failed", "error": f"{type(exc).__name__}: {exc}"[:ERROR_CHARS]},
                               error=ModelError("context_length", str(exc)[:ERROR_CHARS]) if failure is None else None,
                               failure=failure)
            self._respond_to_turn()
            return
        latency = round(self._clock() - t0, 3)
        content, calls = (answer["content"] or "").strip(), answer["calls"]
        self._placeholders()
        message: dict[str, Any] = {"role": "assistant", "content": content}
        if calls:
            message["tool_calls"] = [{"id": c["id"], "type": "function",
                                      "function": {"name": c["name"], "arguments": c["arguments"]}} for c in calls]
        self._history.append(message)
        for c in calls:
            self._open_calls[c["id"]] = {"name": c["name"], "placeholder": None}
            self._emit(ToolCallEvent(self._clock(), call=ToolCall(
                call_id=c["id"], name=c["name"], arguments=c["arguments"] or "{}", response_id=response_id,
                item_id=c["id"])))
        reply = None
        if speakable(content):
            # narration: the reply of a response requested after tool results that issued calls
            reply = self._replies[response_id] = _Reply(
                REPLY_ID.format(n=response_id[len(RESPONSE_ID_PREFIX):]), response_id, message, content,
                narration=bool(calls) and requested)
        self._task = None
        raw = answer["usage"] or {}
        for name in ("prompt_tokens", "completion_tokens"):
            self._tokens[name] = self._tokens.get(name, 0) + (raw.get(name) or 0)
        self._end_response(response_id, "completed", None, usage=Usage(
            tokens={k: raw.get(k) or 0 for k in ("prompt_tokens", "completion_tokens")}, raw=answer["usage"]),
            speech_pending=reply is not None,
            extra={"finish_reason": answer["finish_reason"], "llm_latency_s": latency, "content": content,
                   "tool_calls": [c["name"] for c in calls]})
        if reply is not None:
            self._enqueue(reply)
        self._respond_to_turn()

    def _end_response(self, response_id: str, status: str, details: Any, **fields: Any) -> None:
        self._emit(ResponseDone(self._clock(), response_id=response_id, status=status, details=details, **fields))
        if self._active == response_id:
            self._active = None

    def _placeholders(self) -> int:
        """Before any other message follows a tool call still running: its placeholder result. Returns how
        many were added."""
        added = 0
        for call_id, call in self._open_calls.items():
            if call["placeholder"] is None:
                call["placeholder"] = {"role": "tool", "tool_call_id": call_id, "name": call["name"],
                                       "content": self._config.options.get("call_running", "")}
                self._history.append(call["placeholder"])
                added += 1
        return added

    async def tool_result(self, result: ToolResult, observation: Observation | None = None) -> ToolDelivery:
        output = text_of(result.content)
        call = self._open_calls.pop(result.call_id, None) or {}
        if call.get("placeholder") is not None:
            call["placeholder"]["content"] = output
        else:
            self._history.append({"role": "tool", "tool_call_id": result.call_id, "name": call.get("name"),
                                  "content": output})
        return "sent"

    # ------------------------------------------------------------------ speech
    def _enqueue(self, reply: _Reply) -> None:
        """Into the synthesis backlog; narration still waiting there is superseded."""
        for old in [r for r in self._backlog if r.narration]:
            self._backlog.remove(old)
            self._cut(old, ())
            self._drop(old, "superseded")
        reply.queued_t = self._clock()
        self._backlog.append(reply)
        self._backlog_ready.set()

    async def _speech_worker(self) -> None:
        """The session's one synthesis lane: the replies of the backlog in order."""
        while True:
            while not self._backlog:
                self._backlog_ready.clear()
                await self._backlog_ready.wait()
            self._speaking = self._backlog.pop(0)
            try:
                await self._speak(self._speaking)
            finally:
                self._speaking = None

    async def _speak(self, reply: _Reply) -> None:
        """Synthesise a reply chunk by chunk; each chunk is one playback item."""
        t0, first, compute = self._clock(), None, []
        try:
            for k, text in enumerate(speech_chunks(reply.content)):
                samples = 0
                if speakable(text):
                    t1 = self._clock()
                    answer = await self._speech.synthesise(text.strip(), speech_language(text),
                                                           f"{self._group}/{reply.response_id}")
                    if answer.get("cancelled") or reply.done:  # cut by an interruption, which ended the reply
                        break
                    pcm, rate = base64.b64decode(answer["audio_b64"]), int(answer["sample_rate"])
                    item_id = CHUNK_ID.format(reply=reply.reply_id, k=k)
                    event = AudioOut(self._clock(), response_id=reply.response_id, item_id=item_id,
                                     speech_id=reply.reply_id, pcm=pcm, sample_rate=rate, text=text)
                    samples = _samples(event)
                    first = round(self._clock() - t0, 3) if first is None else first
                    compute.append(answer.get("compute_s"))
                    self._emit(Notice(self._clock(), name="tts_chunk", data={
                        "item_id": item_id, "response_id": reply.response_id, "k": k, "text": text,
                        "duration": round(samples / OUT_RATE, 3), "latency_s": round(self._clock() - t1, 3),
                        "compute_s": answer.get("compute_s"), "queue_s": answer.get("queue_s")}))
                    if samples:
                        self._emit(event)
                        self._emit(AudioEnd(self._clock(), response_id=reply.response_id, item_id=item_id))
                else:
                    self._emit(AudioOut(self._clock(), response_id=reply.response_id, speech_id=reply.reply_id,
                                        item_id=CHUNK_ID.format(reply=reply.reply_id, k=k), text=text))
                reply.parts.append((text, samples))
                reply.transcript += text
            self._finish_reply(reply, "completed")
        finally:
            self._emit(Notice(self._clock(), name="reply_tts_done", data={
                "response_id": reply.response_id, "item_id": reply.reply_id, "status": reply.status or "incomplete",
                "tts_first_audio_s": first, "tts_total_s": round(self._clock() - t0, 3), "tts_compute_s": compute,
                "speech_s": round(sum(n for _, n in reply.parts) / OUT_RATE, 3),
                "queue_wait_s": round(t0 - reply.queued_t, 3)}))

    # ------------------------------------------------------------------ end
    async def stop(self) -> Sequence[AgentEvent]:
        """The trial is over and playback has stopped: discard the request in flight, stop the synthesis (waiting
        at most ``CANCEL_WAIT_S`` for the synthesiser to confirm) and report every reply that was cut or never
        spoken."""
        if self._stopped:
            return ()
        self._stopped = True
        if self._task is not None:
            self._cancel_request("episode_end")
        self._stop_speaking()
        if self._worker is not None:
            self._worker.cancel()
        waiting, self._backlog = self._backlog, []
        for reply in waiting:
            self._drop(reply, "incomplete")
        for reply in self._replies.values():
            self._finish_reply(reply)
        if self._cancels:  # the synthesiser must not go on working for an ended session
            await asyncio.wait(list(self._cancels), timeout=CANCEL_WAIT_S)
        if self._worker is not None:
            await asyncio.gather(self._worker, return_exceptions=True)
        events = [e for e in self._outbox if not isinstance(e, (BaseException, AudioOut, AudioEnd))]
        self._outbox.clear()
        return events

    async def close(self) -> Usage:
        await self.stop()
        tasks = list(self._background)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._http.close()
        return Usage(tokens=dict(self._tokens))


def _samples(event: AudioOut) -> int:
    """Length of an audio event in samples at the playback rate."""
    return round(len(event.pcm) // 2 * OUT_RATE / event.sample_rate)
