"""Nemotron voice chat: a self-hosted realtime WebSocket service with one continuous output stream.

The service takes ``session.update`` with instructions, audio formats and tools, 24 kHz PCM16 audio in 80 ms
frames, and answers with output audio, output transcripts and function calls. What it does not give, the
session supplies:

* **Responses.** Output audio has no item boundaries and is silent between utterances. A spoken response
  ``vc-rN`` (one item, ``vc-rN-a1``) opens at the first voiced packet (peak at least ``VOICE_PEAK_MIN``) or the
  first transcript text, and closes after a run of silent packets (``VOICE_HANGOVER_CHUNKS``, or
  ``DONE_SILENCE_CHUNKS`` once its transcript is final; ``TEXT_ONLY_CLOSE_CHUNKS`` for a response without
  audio) or at ``response.done``. Only voiced packets are played. A function call is a response of its own,
  ``vc-call-N``.
* **Transcripts.** The service reuses one item id, and the final transcript of an utterance can arrive after
  the next one began. A response that closed without its final transcript stays unconfirmed (at most
  ``UNCONFIRMED_LIMIT``); the next final belongs to it unless the response now open is the better match. The
  final :class:`~duplexcua.api.OutputTranscript` of an item is emitted when its text is settled;
  before that, non-final ones carry the item's whole text so far.
* **Speech positions.** A voice-activity event without a position carries ``lag_s``: the service reports
  speech about ``ASR_LAG_S`` late.

The model's text is ASCII: instructions, tool schemas and tool results are transliterated. The start
observation goes into the instructions and is cut so that instructions and tools fit the service's prompt
limit; :meth:`NemotronSession.delivered_state` reports what the model actually received.

Model profile fields: ``model``, ``endpoint`` (a ``ws://`` or ``wss://`` URL) and the authentication fields of
:mod:`duplexcua.agents.auth`. A key is sent only when ``DUPLEXCUA_MODEL_API_KEY`` is set.
"""
from __future__ import annotations

import asyncio
import base64
import collections
import json
import os
import time
import unicodedata
from dataclasses import dataclass
from typing import Any, AsyncIterator, Callable, Mapping
from urllib.parse import urlsplit

import numpy as np

from ...api import (AgentEvent, AudioEnd, AudioFormat, AudioOut, FrameLog, Observation, OutputTranscript,
                    PlaybackProbe, ProviderError, ResponseDone, ResponseStarted, SessionClosed, SessionConfig,
                    SessionError, SessionInfo, SessionRecord, SpeechStarted, SpeechStopped, ToolCall, ToolCallEvent,
                    ToolDelivery, ToolResult, ToolSpec, TrialPolicy, Usage, text_of)
from ..auth import PROFILE_FIELDS, auth_headers, endpoint_problem, key_variable, validate_auth
from ..base import BaseSession
from ..transport import ConnectError, WebSocketTransport

PROTOCOL = "nemotron"
DEFAULT_MODEL = "nemotron-voicechat"
KEY_ENV = "DUPLEXCUA_MODEL_API_KEY"
SAMPLE_RATE = 24000
FRAME_MS = 80
ASR_LAG_S = 0.85  # how long after the user's speech the service reports it
VOICE_PEAK_MIN = 0.01  # peak (of full scale) from which an output packet counts as voiced
VOICE_HANGOVER_CHUNKS = 10  # silent packets that close a response whose transcript is not final
DONE_SILENCE_CHUNKS = 3  # silent packets that close a response whose transcript is final
TEXT_ONLY_CLOSE_CHUNKS = 10  # silent packets that close a response without audio, counted from its final text
UNCONFIRMED_LIMIT = 16  # closed responses that may wait for their final transcript
SETUP_WAIT_S = 30.0
CLOSE_WAIT_S = 3.0
CLOSE_DRAIN_SHARE = 0.9  # part of CLOSE_WAIT_S for the session's own close; the rest for the socket's
MAX_PROMPT_CHARS = 32000  # the service's limit for instructions plus rendered tools
TOOL_TEMPLATE_CHARS = 2137  # what the service adds around the tool list
PAGE_SEPARATOR = "\n\n"
TRUNCATED = "\n...[truncated]"
RESPONSE_ID, CALL_RESPONSE_ID, ITEM_ID, VAD_ITEM_ID = "vc-r{n}", "vc-call-{n}", "{response}-a1", "vc-vad-{n}"
INFRA_ERRORS = frozenset({"internal_error", "inference_timeout", "inference_error", "session_timeout",
                          "infra_error", "instructions_too_long", "server_error", "api_error",
                          "rate_limit_exceeded", "session_expired", "insufficient_quota", "invalid_api_key",
                          "authentication_error", "permission_error"})
PUNCTUATION = str.maketrans({"—": "-", "–": "-", "’": "'", "‘": "'", "“": '"', "”": '"', "…": "...",
                             "\u00a0": " "})

INFO = SessionInfo(
    protocol=PROTOCOL, audio_in=AudioFormat(SAMPLE_RATE, FRAME_MS), audio_out_rate=SAMPLE_RATE,
    turn_detection="server", interruption="local", continuation="auto", output_items="per_response",
    output_end="item_done", speech_text="with_item", observation_edit="none",
    initial_observation_channel="instructions", usage_unit="none",
    policy=TrialPolicy(cancel_at_end=False, speak_turn_opens_on="undisturbed_response", barge_cut=False,
                       quiet_after_tool_result=True, ask_window_speech_end="playback_projected"))


def sanitize_ascii(text: str) -> str:
    """``text`` in ASCII: typographic punctuation replaced, accents dropped, other characters removed."""
    return unicodedata.normalize("NFKD", text.translate(PUNCTUATION)).encode("ascii", "ignore").decode("ascii")


def _ascii_values(value: Any) -> Any:
    if isinstance(value, dict):
        return {sanitize_ascii(k): _ascii_values(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_ascii_values(v) for v in value]
    return sanitize_ascii(value) if isinstance(value, str) else value


def wire_tool(spec: ToolSpec) -> dict[str, Any]:
    """A tool as ``session.update`` takes it, in ASCII."""
    return _ascii_values({"type": "function", "name": spec.name, "description": spec.description,
                          "parameters": {k: v for k, v in spec.parameters.items() if k != "$schema"}})


def validate_profile(profile: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for a model profile this protocol cannot run."""
    allowed = {"protocol", "model", "endpoint", *PROFILE_FIELDS}
    if set(profile) - allowed or not {"model", "endpoint"} <= set(profile):
        raise ValueError(f"invalid {PROTOCOL} fields. Required: ['endpoint', 'model', 'protocol']. Optional: "
                         f"{sorted(PROFILE_FIELDS)}")
    parsed = urlsplit(profile["endpoint"])
    if parsed.scheme not in ("ws", "wss") or not parsed.hostname or parsed.username is not None:
        raise ValueError(endpoint_problem(profile["endpoint"], query=True))
    validate_auth(profile)


def create(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
           playback_probe: PlaybackProbe | None = None, **options: Any) -> "NemotronSession":
    """The session for a model profile."""
    return NemotronSession(profile, frame_log=frame_log, playback_probe=playback_probe, **options)


@dataclass
class _Segment:
    """One spoken response cut out of the output stream."""

    response_id: str
    text: str = ""
    samples: int = 0
    silent_chunks: int = 0
    transcript_done: bool = False

    @property
    def item_id(self) -> str:
        return ITEM_ID.format(response=self.response_id)


class NemotronSession(BaseSession):
    """A Nemotron voice chat session (module docstring)."""

    info = INFO

    def __init__(self, profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
                 playback_probe: PlaybackProbe | None = None, http_session: Callable[[], Any] | None = None,
                 max_prompt_chars: int = MAX_PROMPT_CHARS):
        validate_profile({"protocol": PROTOCOL, **profile})
        super().__init__(frame_log=frame_log, playback_probe=playback_probe)
        self.profile = dict(profile)
        self.model, self.url = profile["model"], profile["endpoint"]
        self.max_prompt_chars = min(max_prompt_chars, MAX_PROMPT_CHARS)
        self._http_session = http_session
        self._key: str | None = None
        self.key_env = key_variable(profile, KEY_ENV)
        self._transport: WebSocketTransport | None = None
        self._config: SessionConfig | None = None
        self._start_page: tuple[str, str] | None = None  # (start observation in full, as delivered), ASCII
        self._prompt_facts: dict[str, Any] = {}
        self._active: _Segment | None = None
        self._unconfirmed: collections.deque[_Segment] = collections.deque()
        self._n_spoken = self._n_calls = self._n_vad = 0
        self._vad_open = False
        self._opened_at: float | None = None
        self._closed_at: float | None = None
        self.end_stats: Any = None  # the statistics of the service's ``session.end``
        self.close_error: str | None = None

    # ------------------------------------------------------------------ helpers
    def secrets(self) -> tuple[str, ...]:
        return (self._key,) if self._key else ()

    def connection_seconds(self) -> float | None:
        if self._opened_at is None:
            return None
        return (self._closed_at or time.monotonic()) - self._opened_at

    async def _send(self, event: Mapping[str, Any]) -> None:
        try:
            await self._transport.send(event)
        except Exception as exc:
            if not _network_error(exc):
                raise
            raise SessionError(f"{type(exc).__name__}: {exc}", "infra", where="send") from None

    async def _receive(self) -> dict[str, Any] | None:
        """The next server event. An error event that is the service's own failure raises."""
        raw = await self._transport.receive()
        if raw is None:
            return None
        event = json.loads(raw)
        self.frame_log.write("receive", event)
        if event["type"] == "error":
            err = event.get("error") if isinstance(event.get("error"), dict) else event
            if err.get("type") in INFRA_ERRORS or err.get("code") in INFRA_ERRORS or any(
                    "rate_limit" in str(err.get(k) or "") for k in ("type", "code")):
                raise SessionError(f"voice chat server error: {err}", "infra")
        elif event["type"] == "session.end":
            self.end_stats = event.get("stats")
        return event

    async def _expect(self, kind: str) -> dict[str, Any]:
        while (ev := await self._receive()) is not None:
            if ev["type"] == "error":
                raise SessionError(f"voice chat setup error: {json.dumps(ev.get('error'))}", "infra", where="setup")
            if ev["type"] == kind:
                return ev
        raise SessionError(f"voice chat WebSocket closed during setup ({self._transport.closed})", "infra",
                           where="setup")

    # ------------------------------------------------------------------ setup
    def session_payload(self, config: SessionConfig) -> dict[str, Any]:
        """The ``session`` object of ``session.update``. The start observation is appended to the instructions
        and cut to the room the prompt limit leaves after the instructions and the tools."""
        tools = [wire_tool(t) for t in config.tools]
        prefix = sanitize_ascii(config.instructions) + PAGE_SEPARATOR
        full = sanitize_ascii(text_of(config.initial_observation.content)) if config.initial_observation else ""
        counted = [{k: v for k, v in tool.items() if k not in ("type", "ack_messages")} for tool in tools]
        tool_chars = TOOL_TEMPLATE_CHARS + len(json.dumps(counted)) if counted else 0
        room = self.max_prompt_chars - len(prefix) - tool_chars
        if room < len(TRUNCATED):
            raise ValueError("the prompt limit must fit the instructions, the tools and the truncation marker")
        page = full if len(full) <= room else full[:room - len(TRUNCATED)] + TRUNCATED
        self._start_page = full, page
        self._prompt_facts = {"start_page_truncated": len(page) < len(full), "start_page_orig_chars": len(full),
                              "start_page_sent_chars": len(page),
                              "rendered_prompt_chars": len(prefix + page) + tool_chars}
        pcm = {"type": "audio/pcm", "rate": SAMPLE_RATE}
        return {"instructions": prefix + page, "audio": {"input": {"format": dict(pcm)},
                                                         "output": {"format": dict(pcm)}}, "tools": tools}

    def delivered_state(self, state_text: str, *, initial: bool = False) -> str | None:
        """The state text of an observation as the model received it: in ASCII, and for the start observation
        cut where the instructions were cut. None when nothing of the state itself was delivered."""
        text = sanitize_ascii(state_text)
        if not initial or self._start_page is None:
            return text
        full, page = self._start_page
        at = full.find(text)
        if at < 0 or self._config.observations.marker not in page:
            return None
        return page[at:]

    async def start(self, config: SessionConfig) -> SessionRecord:
        self._config = config
        payload = self.session_payload(config)
        self._key = os.environ.get(self.key_env) or None
        self._transport = WebSocketTransport(self.url, auth_headers(self.profile, self._key),
                                             frame_log=self.frame_log, http_session=self._http_session)
        try:
            await asyncio.wait_for(self._transport.connect(), SETUP_WAIT_S)
        except (ConnectError, asyncio.TimeoutError) as exc:
            raise SessionError(f"voice chat connect failed: {exc}", "infra", where="connect") from None
        self._opened_at = time.monotonic()
        try:
            echo = await asyncio.wait_for(self._configure(payload), SETUP_WAIT_S)
        except BaseException as exc:
            await self._transport.close()
            if isinstance(exc, asyncio.TimeoutError):
                raise SessionError("voice chat session setup timed out", "infra", where="setup") from None
            raise
        tools = echo.get("tools") or []
        if isinstance(tools, str):
            try:
                tools = json.loads(tools)
            except ValueError:
                raise SessionError("voice chat returned invalid JSON for session.tools", "infra",
                                   where="setup") from None
        if not isinstance(tools, list) or not all(isinstance(t, dict) for t in tools):
            raise SessionError("voice chat returned an invalid session.tools list", "infra", where="setup")
        return SessionRecord(model=self.model, voice=None, endpoint=self.url,
                             session_echo={k: v for k, v in echo.items() if k != "tools"},
                             tools=tuple(t.get("name") for t in tools),
                             notes={"provider": PROTOCOL, "start_page_channel": "instructions",
                                    "start_observation": self._start_page[1], **self._prompt_facts})

    async def _configure(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        await self._expect("session.created")
        await self._send({"type": "session.update", "session": payload})
        return (await self._expect("session.updated"))["session"]

    # ------------------------------------------------------------------ audio in
    async def send_audio(self, frame: bytes) -> None:
        await self._send({"type": "input_audio_buffer.append", "audio": base64.b64encode(frame).decode("ascii")})

    # ------------------------------------------------------------------ events
    async def events(self) -> AsyncIterator[AgentEvent]:
        while (ev := await self._receive()) is not None:
            for out in self._decode(ev):
                yield out
        yield SessionClosed(time.monotonic(), reason=self._transport.closed or "", by="server")

    def _decode(self, ev: Mapping[str, Any]) -> list[AgentEvent]:
        kind, t = ev["type"], time.monotonic()
        if kind == "input_audio_buffer.speech_started":
            self._n_vad += 1
            self._vad_open = True
            ms = ev.get("audio_start_ms") or None
            return [SpeechStarted(t, item_id=VAD_ITEM_ID.format(n=self._n_vad), audio_ms=ms,
                                  lag_s=None if ms else ASR_LAG_S)]
        if kind == "input_audio_buffer.speech_stopped":
            if not self._vad_open:
                return []
            self._vad_open = False
            ms = ev.get("audio_end_ms") or None
            return [SpeechStopped(t, item_id=VAD_ITEM_ID.format(n=self._n_vad), audio_ms=ms,
                                  lag_s=None if ms else ASR_LAG_S)]
        if kind == "response.output_audio.delta":
            return self._audio(t, ev["delta"])
        if kind == "response.output_audio_transcript.delta" and ev.get("delta"):
            out = self._close(t) if self._active and self._active.transcript_done else []
            out += self._open(t)
            self._active.text += ev["delta"]
            return out + [self._text_so_far(t, self._active)]
        if kind == "response.output_audio_transcript.done" and ev.get("transcript"):
            return self._final_transcript(t, ev["transcript"])
        if kind == "response.done":
            return self._close(t)
        if kind == "response.function_call_arguments.done":
            self._n_calls += 1
            rid = CALL_RESPONSE_ID.format(n=self._n_calls)
            call = ToolCall(call_id=ev["call_id"], name=ev["name"], arguments=ev.get("arguments") or "{}",
                            response_id=rid, item_id=ev.get("item_id") or ev["call_id"])
            return [ResponseStarted(t, response_id=rid, requested=False, kind="tools"), ToolCallEvent(t, call=call),
                    ResponseDone(t, response_id=rid, status="completed")]
        if kind == "session.end":
            raise SessionError("voice chat session ended before the trial ended", "infra")
        if kind == "error":
            return [ProviderError(t, data={"error": ev.get("error")})]
        return []

    def _open(self, t: float) -> list[AgentEvent]:
        if self._active is not None:
            return []
        self._n_spoken += 1
        self._active = _Segment(RESPONSE_ID.format(n=self._n_spoken))
        return [ResponseStarted(t, response_id=self._active.response_id, requested=False)]

    @staticmethod
    def _text_so_far(t: float, s: _Segment) -> OutputTranscript:
        return OutputTranscript(t, response_id=s.response_id, item_id=s.item_id, text=s.text, final=False)

    @staticmethod
    def _settled(t: float, s: _Segment) -> OutputTranscript:
        return OutputTranscript(t, response_id=s.response_id, item_id=s.item_id, text=s.text, final=True,
                                status="completed")

    def _audio(self, t: float, delta: str) -> list[AgentEvent]:
        pcm = np.frombuffer(base64.b64decode(delta), dtype="<i2")
        if not pcm.size:
            return []
        peak = max(-int(pcm.min()), int(pcm.max())) / 32768.0
        if peak >= VOICE_PEAK_MIN:
            out = self._open(t)
            s = self._active
            s.samples += pcm.size
            s.silent_chunks = 0
            return out + [AudioOut(t, response_id=s.response_id, item_id=s.item_id, pcm=pcm.tobytes(),
                                   sample_rate=SAMPLE_RATE)]
        s = self._active
        if s is None:
            return []
        s.silent_chunks += 1
        if s.samples:
            limit = DONE_SILENCE_CHUNKS if s.transcript_done else VOICE_HANGOVER_CHUNKS
        elif s.transcript_done:
            limit = TEXT_ONLY_CLOSE_CHUNKS
        else:
            return []
        return self._close(t) if s.silent_chunks >= limit else []

    def _close(self, t: float) -> list[AgentEvent]:
        s = self._active
        if s is None:
            return []
        self._active = None
        out: list[AgentEvent] = [
            AudioEnd(t, response_id=s.response_id, item_id=s.item_id, final_for_response=True),
            ResponseDone(t, response_id=s.response_id, status="completed", output_items=(s.item_id,))]
        if not s.transcript_done and (s.text or s.samples):
            if len(self._unconfirmed) == UNCONFIRMED_LIMIT:
                out.append(self._settled(t, self._unconfirmed.popleft()))
            self._unconfirmed.append(s)
        else:
            out.append(self._settled(t, s))
        return out

    def _final_transcript(self, t: float, final: str) -> list[AgentEvent]:
        """A final transcript: of the oldest unconfirmed response, unless the open one matches it better."""
        s, out = self._active, []
        if self._unconfirmed:
            prev = self._unconfirmed.popleft()
            prev_match = bool(prev.text and final.startswith(prev.text))
            active_match = bool(s and s.text and final.startswith(s.text))
            if not (active_match and (not prev_match or len(s.text) > len(prev.text))):
                prev.text = final
                return [self._settled(t, prev)]
            out.append(self._settled(t, prev))  # the open response wins: the older partial stays as received
        if s is None:
            return out
        if not s.samples and not s.transcript_done:
            s.silent_chunks = 0  # the wait of a response without audio counts from its first final
        s.text, s.transcript_done = final, True
        out.append(self._text_so_far(t, s))
        if s.samples and s.silent_chunks >= DONE_SILENCE_CHUNKS:
            out += self._close(t)
        return out

    # ------------------------------------------------------------------ client actions
    async def tool_result(self, result: ToolResult, observation: Observation | None = None) -> ToolDelivery:
        payload = json.dumps({"result": sanitize_ascii(text_of(result.content))}, ensure_ascii=True)
        await self._send({"type": "conversation.item.create", "item": {
            "type": "function_call_output", "call_id": result.call_id, "output": payload}})
        return "sent"

    async def close(self) -> Usage:
        """Ask the service to close, read until its ``session.end`` and close the socket, all within
        ``CLOSE_WAIT_S``. A failure here is kept in :attr:`close_error`."""
        if self._transport is None or self._opened_at is None:
            return Usage()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CLOSE_WAIT_S
        try:
            if self._transport.closed is None:
                try:
                    await asyncio.wait_for(self._drain(), CLOSE_WAIT_S * CLOSE_DRAIN_SHARE)
                except Exception as exc:  # a late inference error or frame is only diagnostic now
                    self.close_error = str(exc) or type(exc).__name__
            await asyncio.wait_for(self._transport.close(), max(0, deadline - loop.time()))
        except Exception as exc:
            self.close_error = self.close_error or str(exc) or type(exc).__name__
        finally:
            self._closed_at = time.monotonic()
        return Usage()

    async def _drain(self) -> None:
        await self._send({"type": "session.close"})
        while (ev := await self._receive()) is not None and ev["type"] != "session.end":
            pass


def _network_error(exc: BaseException) -> bool:
    import aiohttp

    return isinstance(exc, (aiohttp.ClientError, ConnectionError, TimeoutError))
