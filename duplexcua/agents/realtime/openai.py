"""OpenAI Realtime, and servers that speak the same wire format.

Speech in, speech out and tool calls over the Realtime WebSocket API. The session uses server voice activity
detection with ``create_response`` and ``interrupt_response``: the server finds the user's speech, cancels a
response in progress when it starts and answers when it stops. After tool results the client asks for the next
response itself (``request_response``).

Context editing. Only the newest observation stays in the conversation: the start page item is deleted when
the first tool result with an observation arrives, and an older result is replaced by a copy whose observation
is the fold text (:class:`duplexcua.api.ObservationPolicy`). On a barge-in the playing item is truncated
to what was heard and queued items are deleted.

Model profile fields: ``model``; optional ``endpoint`` (a ``wss://`` URL of a compatible server; without it the
official endpoint is used), ``output_voice``, and the authentication fields of :mod:`duplexcua.agents.auth`
(by default the key is sent as ``Authorization: Bearer``). The API key is read from the environment and never
written.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
from typing import Any, AsyncIterator, Callable, Mapping, Sequence
from urllib.parse import urlencode, urlsplit

from ...api import (AgentEvent, AudioEnd, AudioFormat, AudioOut, ContentBlock, FrameLog, HeardAudio, ModelError,
                    Notice, Observation, OutputTranscript, PlaybackProbe, ProviderError, ResponseDone,
                    ResponseStarted, SessionClosed, SessionConfig, SessionError, SessionInfo, SessionRecord,
                    SpeechStarted, SpeechStopped, ToolCall, ToolCallEvent, ToolDelivery, ToolResult, ToolSpec, TrialPolicy,
                    Usage, text_of)
from ..auth import PROFILE_FIELDS, auth_headers, key_variable, validate_auth
from ..base import BaseSession
from ..transport import ConnectError, RedirectRefused, WebSocketTransport

PROTOCOL = "openai_realtime"
OFFICIAL_URL = "wss://api.openai.com/v1/realtime?model={model}"
DEFAULT_MODEL, DEFAULT_VOICE = "gpt-realtime-2.1", "marin"
SAMPLE_RATE = 24000  # audio/pcm: 24 kHz mono PCM16, in and out
FRAME_MS = 100
OFFICIAL_KEY_ENV = "OPENAI_API_KEY"
COMPATIBLE_KEY_ENV = "DUPLEXCUA_MODEL_API_KEY"
COMPATIBLE_SETUP_TIMEOUT_S = 30.0
# USD per 1M tokens.
PRICES = {"gpt-realtime-2.1": {"text_in": 4.0, "text_cached": 0.4, "audio_in": 32.0, "audio_cached": 0.4,
                               "image_in": 5.0, "image_cached": 0.5, "text_out": 24.0, "audio_out": 64.0}}
# Threshold, prefix padding and silence duration are left at the API defaults.
TURN_DETECTION = {"type": "server_vad", "create_response": True, "interrupt_response": True}
# error.type / error.code values that are the API's or the account's, not the model's. Any type or code that
# contains "rate_limit" is an infrastructure error too.
QUOTA_ERRORS = frozenset({"insufficient_quota", "invalid_api_key", "authentication_error", "permission_error"})
INFRA_ERRORS = frozenset({"server_error", "api_error", "rate_limit_exceeded", "session_expired"})
QUOTA_HTTP_STATUSES = (401, 403)
# Client-assigned ids of conversation items and requests.
START_PAGE_ID = "dcx_page0"
OUTPUT_ID = "dcx_o{n:04d}"
FOLDED_SUFFIX = "f"
RESPONSE_REQUEST_ID = "dcx_rc{n}"
RESPONSE_REQUEST_PREFIX = "dcx_rc"
SESSION_ECHO_FIELDS = ("model", "output_modalities", "audio", "instructions", "tool_choice", "reasoning",
                       "truncation", "max_output_tokens")

INFO = SessionInfo(
    protocol=PROTOCOL, audio_in=AudioFormat(SAMPLE_RATE, FRAME_MS), audio_out_rate=SAMPLE_RATE,
    turn_detection="server", interruption="truncate", continuation="explicit", output_items="server",
    output_end="item_done", speech_text="with_item", observation_edit="fold", initial_observation_channel="item",
    usage_unit="tokens_usd", policy=TrialPolicy(queued_barge="local"))


def validate_profile(profile: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for a model profile this protocol cannot run."""
    allowed = {"protocol", "model", "endpoint", "output_voice", *PROFILE_FIELDS}
    if set(profile) - allowed or "model" not in profile:
        raise ValueError(f"invalid {PROTOCOL} fields. Required: ['model', 'protocol']. Optional: "
                         f"{sorted(allowed - {'model', 'protocol'})}")
    validate_auth(profile)
    if "endpoint" in profile:
        check_endpoint(profile["endpoint"])
    elif profile["model"] not in PRICES:
        raise ValueError(f"supply the full wss endpoint for this model: without one, only {', '.join(PRICES)} is "
                         "accepted, because its price is built in (for another OpenAI model, set endpoint to "
                         "wss://api.openai.com/v1/realtime)")


def check_endpoint(endpoint: str) -> None:
    parsed = urlsplit(endpoint)
    if (parsed.scheme not in ("ws", "wss") or not parsed.hostname or parsed.username is not None
            or parsed.port == 0 or re.search(r"[\s\\?#{}\x00-\x1f\x7f]", endpoint)):
        raise ValueError("Realtime endpoint must be a credential-free WS(S) URL without query or fragment")


def create(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
           playback_probe: PlaybackProbe | None = None, **options: Any) -> "OpenAIRealtimeSession":
    """The session for a model profile: the compatible-server variant when the profile names an endpoint."""
    auth = {k: profile[k] for k in PROFILE_FIELDS if k in profile}
    if "endpoint" in profile:
        return CompatibleRealtimeSession(profile["endpoint"], profile["model"], profile.get("output_voice"),
                                         frame_log=frame_log, playback_probe=playback_probe, auth=auth, **options)
    return OpenAIRealtimeSession(profile.get("model", DEFAULT_MODEL), profile.get("output_voice", DEFAULT_VOICE),
                                 frame_log=frame_log, playback_probe=playback_probe, auth=auth, **options)


def classify_error(err: Mapping[str, Any]) -> str | None:
    """``"quota"``, ``"rate_limit"`` or ``"infra"`` for an error object that is the API's or the account's, None
    for a request error or a model error (the session goes on)."""
    keys = {str(err.get(k) or "") for k in ("type", "code")} - {""}
    if keys & QUOTA_ERRORS:
        return "quota"
    if any("rate_limit" in k for k in keys):
        return "rate_limit"
    return "infra" if keys & INFRA_ERRORS else None


def rate_limit_info(err: Mapping[str, Any], where: str) -> dict[str, Any] | None:
    """The details of an error object that names a rate limit, else None. ``retry_after_s`` is read from
    "try again in 757ms / 3.179s" in the message."""
    if not any("rate_limit" in str(err.get(k) or "") for k in ("type", "code")):
        return None
    message = str(err.get("message") or "")
    m = re.search(r"try again in ([0-9.]+)\s*(ms|s)\b", message)
    return {"where": where, "type": err.get("type"), "code": err.get("code"), "message": message,
            "retry_after_s": round(float(m.group(1)) / (1000 if m.group(2) == "ms" else 1), 3) if m else None}


def cost_usd(usage: Mapping[str, Any], prices: Mapping[str, float]) -> float:
    """USD of one response's usage. Cached tokens are a part of the input tokens."""
    i, o = usage.get("input_token_details") or {}, usage.get("output_token_details") or {}
    c = i.get("cached_tokens_details") or {}
    total = 0.0
    for kind in ("text", "audio", "image"):
        cached = c.get(f"{kind}_tokens") or 0
        total += ((i.get(f"{kind}_tokens") or 0) - cached) * prices[f"{kind}_in"] + cached * prices[f"{kind}_cached"]
    total += (o.get("text_tokens") or 0) * prices["text_out"] + (o.get("audio_tokens") or 0) * prices["audio_out"]
    return total / 1e6


def token_counts(usage: Mapping[str, Any]) -> dict[str, int]:
    """Token counts of one usage object by kind: ``text_in``, ``text_cached``, ..., ``audio_out``."""
    i, o = usage.get("input_token_details") or {}, usage.get("output_token_details") or {}
    c = i.get("cached_tokens_details") or {}
    out = {}
    for kind in ("text", "audio", "image"):
        out[f"{kind}_in"] = i.get(f"{kind}_tokens") or 0
        out[f"{kind}_cached"] = c.get(f"{kind}_tokens") or 0
    for kind in ("text", "audio"):
        out[f"{kind}_out"] = o.get(f"{kind}_tokens") or 0
    return out


def wire_tool(spec: ToolSpec) -> dict[str, Any]:
    """A tool as the Realtime ``session.update`` takes it."""
    return {"type": "function", "name": spec.name, "description": spec.description,
            "parameters": {k: v for k, v in spec.parameters.items() if k != "$schema"}}


class OpenAIRealtimeSession(BaseSession):
    """A session on the official Realtime endpoint."""

    info = INFO
    key_env = OFFICIAL_KEY_ENV
    prices: Mapping[str, Mapping[str, float]] | None = PRICES
    quota_http_statuses: tuple[int, ...] = QUOTA_HTTP_STATUSES  # handshake answers that mean "no access"

    def __init__(self, model: str = DEFAULT_MODEL, voice: str | None = DEFAULT_VOICE, *,
                 url: str = OFFICIAL_URL, frame_log: FrameLog | None = None,
                 playback_probe: PlaybackProbe | None = None, http_session: Callable[[], Any] | None = None,
                 auth: Mapping[str, Any] | None = None):
        """``auth``: the profile's authentication fields (:mod:`duplexcua.agents.auth`)."""
        super().__init__(frame_log=frame_log, playback_probe=playback_probe)
        self.model, self.voice = model, voice
        self._auth = dict(auth or {})
        self.key_env = key_variable(self._auth, type(self).key_env)
        self.url = url.format(model=model)
        self._price = self.prices[model] if self.prices is not None else None
        self._http_session = http_session
        self._key: str | None = None
        self._transport: WebSocketTransport | None = None
        self._config: SessionConfig | None = None
        self._tools: list[dict[str, Any]] = []
        self._transcripts: dict[str, str] = {}  # assistant message item id -> transcript so far
        self._call_items: dict[str, str | None] = {}  # call_id -> id of its function_call item
        self._snapshots: list[tuple[str, str | None, str, str]] = []  # (output item, call item, call_id, text)
        self._page_item: str | None = None
        self._n_outputs = self._n_requests = 0
        self._tokens: dict[str, int] = {}
        self._cost = 0.0

    # ------------------------------------------------------------------ helpers
    def secrets(self) -> tuple[str, ...]:
        return (self._key,) if self._key else ()

    def scrub(self, text: str) -> str:
        """``text`` without the API key (a provider may echo it in an error)."""
        return text.replace(self._key, "***") if self._key else text

    def _scrubbed(self, value: Any) -> Any:
        return json.loads(self.scrub(json.dumps(value, ensure_ascii=False)))

    def decode(self, raw: str | bytes) -> dict[str, Any]:
        return json.loads(raw)

    async def _send(self, event: Mapping[str, Any]) -> None:
        try:
            await self._transport.send(event)
        except Exception as exc:
            if not _network_error(exc):
                raise
            raise SessionError(self.scrub(f"{type(exc).__name__}: {exc}"), "infra", where="send") from None

    async def _receive(self) -> dict[str, Any] | None:
        raw = await self._transport.receive()
        if raw is None:
            return None
        event = self.decode(raw)
        self.frame_log.write("receive", event)
        return event

    async def _expect(self, kinds: Sequence[str]) -> dict[str, Any]:
        """The next server event of one of ``kinds`` during setup; an error event raises."""
        while (ev := await self._receive()) is not None:
            if ev["type"] == "error":
                err = ev.get("error") or {}
                limit = rate_limit_info(err, "setup")
                raise SessionError(self.scrub(f"Realtime setup error: {json.dumps(ev.get('error'))}"),
                                   classify_error(err) or "infra", where="setup",
                                   details={"rate_limit": self._scrubbed(limit)} if limit else None)
            if ev["type"] in kinds:
                return ev
        raise SessionError(f"Realtime WebSocket closed during setup ({self.scrub(self._transport.closed or '')})",
                           "infra", where="setup")

    # ------------------------------------------------------------------ setup
    def _transport_options(self) -> dict[str, Any]:
        return {}

    def session_payload(self, config: SessionConfig) -> dict[str, Any]:
        """The ``session`` object of ``session.update``."""
        pcm = {"type": "audio/pcm", "rate": SAMPLE_RATE}
        return {"type": "realtime", "instructions": config.instructions, "output_modalities": ["audio"],
                "audio": {"input": {"format": dict(pcm), "turn_detection": dict(TURN_DETECTION)},
                          "output": {"format": dict(pcm), "voice": self.voice}},
                "tools": self._tools, "tool_choice": "auto"}

    def _check_echo(self, session: Mapping[str, Any]) -> None:
        return None

    async def start(self, config: SessionConfig) -> SessionRecord:
        self._key = os.environ.get(self.key_env)
        if not self._key:
            raise SessionError(f"{self.key_env} is not set", "quota", where="connect")
        self._config = config
        self._tools = [wire_tool(t) for t in config.tools]
        self._transport = WebSocketTransport(self.url, auth_headers(self._auth, self._key),
                                             frame_log=self.frame_log, http_session=self._http_session,
                                             **self._transport_options())
        try:
            await self._transport.connect()
        except RedirectRefused:
            raise SessionError("Realtime endpoint redirected the WebSocket handshake", "infra",
                               where="connect") from None
        except ConnectError as exc:
            message = self.scrub(f"Realtime connect failed: {exc}")
            details = None
            if exc.status == 429:
                after = exc.headers.get("Retry-After")
                details = {"rate_limit": {"where": "handshake", "type": "http", "code": 429, "message": message,
                                          "retry_after_s": float(after) if re.fullmatch(r"[0-9.]+", after or "")
                                          else None}}
            kind = ("quota" if exc.status in self.quota_http_statuses
                    else "rate_limit" if exc.status == 429 else "infra")
            raise SessionError(message, kind, where="connect", status=exc.status, details=details) from None
        return await self._configure(config)

    async def _configure(self, config: SessionConfig) -> SessionRecord:
        await self._expect(("session.created",))
        await self._send({"type": "session.update", "session": self.session_payload(config)})
        echo = (await self._expect(("session.updated",)))["session"]
        self._check_echo(echo)
        if config.initial_observation is not None:
            self._page_item = START_PAGE_ID
            await self._send({"type": "conversation.item.create",
                              "item": self._page_message(START_PAGE_ID, config.initial_observation.content)})
            await self._expect(("conversation.item.added", "conversation.item.created"))
        return SessionRecord(model=self.model, voice=self.voice, endpoint=self.url,
                             session_echo={k: echo.get(k) for k in SESSION_ECHO_FIELDS},
                             tools=tuple(t.get("name") for t in echo.get("tools") or []),
                             notes={"prices_per_1m": self._price} if self._price is not None else {"pricing": None})

    @staticmethod
    def _page_message(item_id: str, content: Sequence[ContentBlock]) -> dict[str, Any]:
        """Page state as a user message."""
        return {"type": "message", "role": "user", "id": item_id,
                "content": [{"type": "input_text", "text": text_of(content)}]}

    # ------------------------------------------------------------------ audio in
    async def send_audio(self, frame: bytes) -> None:
        await self._send({"type": "input_audio_buffer.append", "audio": base64.b64encode(frame).decode()})

    # ------------------------------------------------------------------ events
    async def events(self) -> AsyncIterator[AgentEvent]:
        while (ev := await self._receive()) is not None:
            for out in self._decode(ev):
                yield out
        yield SessionClosed(time.monotonic(), reason=self.scrub(self._transport.closed or ""), by="server")

    def _decode(self, ev: Mapping[str, Any]) -> list[AgentEvent]:
        kind, t = ev["type"], time.monotonic()
        if kind == "input_audio_buffer.speech_started":
            return [SpeechStarted(t, item_id=ev.get("item_id"), audio_ms=ev.get("audio_start_ms"))]
        if kind == "input_audio_buffer.speech_stopped":
            return [SpeechStopped(t, item_id=ev.get("item_id"), audio_ms=ev.get("audio_end_ms"))]
        if kind == "response.created":
            return [ResponseStarted(t, response_id=ev["response"]["id"])]
        if kind == "response.output_item.added" and ev["item"].get("type") == "message":
            self._transcripts.setdefault(ev["item"]["id"], "")
        elif kind == "response.output_audio.delta":
            self._transcripts.setdefault(ev["item_id"], "")
            return [AudioOut(t, response_id=ev.get("response_id"), item_id=ev["item_id"],
                             pcm=base64.b64decode(ev["delta"]), sample_rate=SAMPLE_RATE)]
        elif kind == "response.output_audio_transcript.delta":
            self._transcripts[ev["item_id"]] = self._transcripts.get(ev["item_id"], "") + ev.get("delta", "")
        elif kind == "response.output_audio.done":
            return [AudioEnd(t, response_id=ev.get("response_id"), item_id=ev["item_id"])]
        elif kind == "response.output_item.done":
            return self._item_done(t, ev)
        elif kind == "response.done":
            return [self._response_done(t, ev["response"])]
        elif kind == "conversation.item.truncated":
            return [Notice(t, name="audio_truncated", data={"item_id": ev.get("item_id"),
                                                             "audio_end_ms": ev.get("audio_end_ms")})]
        elif kind == "error":
            return [self._error(t, ev.get("error") or {})]
        return []

    def _item_done(self, t: float, ev: Mapping[str, Any]) -> list[AgentEvent]:
        item, rid = ev["item"], ev.get("response_id")
        if item.get("type") == "message":
            text = next((c.get("transcript") for c in item.get("content") or [] if c.get("transcript")),
                        self._transcripts.get(item["id"], ""))
            return [AudioEnd(t, response_id=rid, item_id=item["id"]),
                    OutputTranscript(t, response_id=rid, item_id=item["id"], text=text, final=True,
                                     status=item.get("status"))]
        if item.get("type") == "function_call" and item.get("status") == "completed":
            self._call_items[item["call_id"]] = item["id"]
            return [ToolCallEvent(t, call=ToolCall(call_id=item["call_id"], name=item["name"],
                                                   arguments=item.get("arguments") or "{}", response_id=rid,
                                                   item_id=item["id"]))]
        return []

    def _response_done(self, t: float, resp: Mapping[str, Any]) -> ResponseDone:
        rid, status = resp.get("id"), resp.get("status")
        raw = resp.get("usage") or {}
        counts = token_counts(raw)
        for key, n in counts.items():
            self._tokens[key] = self._tokens.get(key, 0) + n
        cost = cost_usd(raw, self._price) if self._price is not None else None
        if cost is not None:
            self._cost += cost
        details = self._scrubbed(resp.get("status_details"))
        err = ((details or {}).get("error") or {}) if status == "failed" else {}
        kind = classify_error(err)
        failure = model_error = None
        if kind:
            limit = rate_limit_info(err, "response.done")
            failure = SessionError(self.scrub(f"response {rid} failed: {json.dumps(err, ensure_ascii=False)}"), kind,
                                   where="response", code=err.get("code"),
                                   details={"rate_limit": limit} if limit else None)
        elif status == "failed":
            model_error = ModelError("failed_response", str(err.get("message") or ""), err.get("code"))
        return ResponseDone(t, response_id=rid, status=status,
                            usage=Usage(tokens=counts, cost=cost, currency="USD" if cost is not None else None,
                                        raw=raw),
                            output_items=tuple(o.get("id") for o in resp.get("output") or []),
                            error=model_error, failure=failure, details=details)

    def _error(self, t: float, err: Mapping[str, Any]) -> ProviderError:
        data = self._scrubbed({"error_type": err.get("type"), "code": err.get("code"), "param": err.get("param"),
                               "event_id": err.get("event_id"), "message": str(err.get("message"))})
        kind = classify_error(err)
        failure = None
        if kind:
            limit = rate_limit_info(err, "error")
            failure = SessionError(self.scrub(f"Realtime error event: {json.dumps(err, ensure_ascii=False)}"), kind,
                                   where="receive", code=err.get("code"),
                                   details={"rate_limit": self._scrubbed(limit)} if limit else None)
        refused = "response" if (err.get("event_id") or "").startswith(RESPONSE_REQUEST_PREFIX) else None
        return ProviderError(t, data=data, refused=refused, failure=failure)

    # ------------------------------------------------------------------ client actions
    async def tool_result(self, result: ToolResult, observation: Observation | None = None) -> ToolDelivery:
        policy = self._config.observations
        self._n_outputs += 1
        item_id = OUTPUT_ID.format(n=self._n_outputs)
        output = text_of(result.content)
        carries_observation = policy.marker in output
        if carries_observation:
            if self._page_item and policy.drop_initial:
                await self._send({"type": "conversation.item.delete", "item_id": self._page_item})
                self._page_item = None
            while len(self._snapshots) >= policy.keep:
                old, call_item, call_id, text = self._snapshots.pop(0)
                await self._send({"type": "conversation.item.delete", "item_id": old})
                await self._send({"type": "conversation.item.create", "previous_item_id": call_item, "item": {
                    "type": "function_call_output", "id": old + FOLDED_SUFFIX, "call_id": call_id,
                    "output": text.split(policy.marker)[0].rstrip() + "\n" + policy.folded_text}})
            self._snapshots.append((item_id, self._call_items.get(result.call_id), result.call_id, output))
        await self._send({"type": "conversation.item.create", "item": {
            "type": "function_call_output", "id": item_id, "call_id": result.call_id, "output": output}})
        return "sent"

    async def request_response(self) -> None:
        self._n_requests += 1
        await self._send({"type": "response.create", "event_id": RESPONSE_REQUEST_ID.format(n=self._n_requests)})

    async def interrupt(self, heard: Sequence[HeardAudio]) -> None:
        """Truncate the item that was playing to what was heard and delete the items never played."""
        for item in heard:
            if item.started:
                await self._send({"type": "conversation.item.truncate", "item_id": item.item_id, "content_index": 0,
                                  "audio_end_ms": item.played_ms})
        for item in heard:
            if not item.started:
                await self._send({"type": "conversation.item.delete", "item_id": item.item_id})

    async def cancel_response(self) -> None:
        await self._send({"type": "response.cancel"})

    async def close(self) -> Usage:
        if self._transport is not None:
            await self._transport.close()
        return Usage(tokens=dict(self._tokens), cost=round(self._cost, 4) if self._price is not None else None,
                     currency="USD" if self._price is not None else None)


class CompatibleRealtimeSession(OpenAIRealtimeSession):
    """The Realtime wire format on a user-selected endpoint with its own credential.

    Differences from the official endpoint: no price table, the handshake may not redirect, setup is bounded
    by ``COMPATIBLE_SETUP_TIMEOUT_S``, the configured session must be confirmed by the server field by field,
    frames are validated, and decoded values are scrubbed of the key.
    """

    key_env = COMPATIBLE_KEY_ENV
    prices = None

    def __init__(self, endpoint: str, model: str, voice: str | None = None, **kwargs: Any):
        check_endpoint(endpoint)
        super().__init__(model, voice, url=endpoint + "?" + urlencode({"model": model}), **kwargs)

    def _transport_options(self) -> dict[str, Any]:
        return {"refuse_redirects": True, "total_timeout_s": COMPATIBLE_SETUP_TIMEOUT_S}

    def session_payload(self, config: SessionConfig) -> dict[str, Any]:
        payload = super().session_payload(config)
        if self.voice is None:
            del payload["audio"]["output"]["voice"]
        return payload

    async def _configure(self, config: SessionConfig) -> SessionRecord:
        try:
            record = await asyncio.wait_for(super()._configure(config), timeout=COMPATIBLE_SETUP_TIMEOUT_S)
        except asyncio.TimeoutError:
            raise SessionError("Realtime endpoint timed out configuring the session", "infra",
                               where="setup") from None
        return SessionRecord(model=record.model, voice=self.voice, endpoint=record.endpoint,
                             session_echo=record.session_echo, tools=record.tools,
                             notes={**record.notes, "provider": "openai_realtime_compatible"})

    def _check_echo(self, session: Mapping[str, Any]) -> None:
        pcm = {"type": "audio/pcm", "rate": SAMPLE_RATE}
        try:
            output, source = session["audio"]["output"], session["audio"]["input"]
            vad, tools = source["turn_detection"], session.get("tools")
            if (session["model"] != self.model or session["type"] != "realtime"
                    or session["output_modalities"] != ["audio"]
                    or output["format"] != pcm or source["format"] != pcm
                    or vad["type"] != "server_vad" or vad["create_response"] is not True
                    or vad["interrupt_response"] is not True
                    or (self.voice and output.get("voice", self.voice) != self.voice)
                    or (tools is not None and {t["name"] for t in tools} != {t["name"] for t in self._tools})):
                raise SessionError("Realtime session.updated disagrees with the requested session", "infra",
                                   where="setup")
        except (AttributeError, TypeError, KeyError):
            raise SessionError("Incomplete Realtime session.updated", "infra", where="setup") from None
        if self.voice is None:
            self.voice = output.get("voice")

    def decode(self, raw: str | bytes) -> dict[str, Any]:
        if isinstance(raw, bytes):
            raise SessionError("Expected Realtime JSON text frames", "infra")
        try:
            event = json.loads(raw)
        except ValueError:
            raise SessionError("Invalid Realtime JSON frame", "infra") from None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise SessionError("Missing Realtime event type", "infra")
        if event["type"] == "session.created":
            session = event.get("session", {})
            if not isinstance(session, dict) or session.get("model", self.model) != self.model:
                raise SessionError("Realtime session.created model mismatch", "infra")
        if event["type"] == "session.updated" and not isinstance(event.get("session"), dict):
            raise SessionError("Missing Realtime session.updated session", "infra")
        return _scrub_values(event, self._key)


def _scrub_values(value: Any, key: str | None) -> Any:
    """``value`` with the key removed from every string, object keys included."""
    if isinstance(value, str):
        return value.replace(key, "***") if key else value
    if isinstance(value, dict):
        return {_scrub_values(k, key): _scrub_values(v, key) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub_values(v, key) for v in value]
    return value


def _network_error(exc: BaseException) -> bool:
    import aiohttp

    return isinstance(exc, (aiohttp.ClientError, ConnectionError, TimeoutError))
