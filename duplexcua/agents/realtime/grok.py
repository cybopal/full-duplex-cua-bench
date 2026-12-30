"""Grok Voice: the Realtime wire format with a flat session object, acknowledged history edits and usage in
seconds.

Differences from :mod:`duplexcua.agents.realtime.openai`, on which this session is built:

* ``session.update`` takes ``voice``, ``turn_detection`` and ``input_audio_transcription`` at the top level and
  no ``type``, ``output_modalities`` or ``tool_choice``. The echo must confirm JSON transport, 24 kHz PCM, server
  voice activity detection and the tools; the model and voice the server reports are the ones recorded (the
  requested model may be an alias).
* Errors are untyped. Every request carries a client ``event_id`` so that an error can be tied to the request it
  refuses, and :func:`normalize_error` maps the provider's codes and messages onto the kinds the benchmark
  knows. A refused audio append, item creation or response request is a provider failure; a refused truncation
  or deletion is not.
* History edits are acknowledged. Folding an older observation waits for the server to confirm each deletion
  and re-creation, and uses the item ids the server assigned. A refused edit is recorded and the session goes
  on; an edit that is not answered is a provider failure.
* Usage is audio seconds: ``output_audio_seconds`` per response and a running ``billable_audio_seconds`` meter,
  both read from the top level of ``response.done``. There is no price table.
* The usage of a response cancelled at the end of a trial arrives late: :meth:`GrokSession.close` keeps
  reading for a moment before it closes the socket, and a provider failure found there is raised.

Model profile fields: ``model``; optional ``endpoint`` (a ``wss://`` URL without query; default the official
one), ``output_voice``, ``page`` (``user_item``: the start observation is a conversation item, the default;
``instructions``: it is appended to the instructions) and the authentication fields of
:mod:`duplexcua.agents.auth`. The key is read from ``XAI_API_KEY``.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import warnings
from typing import Any, Mapping
from urllib.parse import urlencode, urlsplit

from ...api import (AgentEvent, FrameLog, Notice, Observation, PlaybackProbe, ResponseDone, SessionConfig,
                    SessionError, SessionInfo, SessionRecord, SpeechStarted, SpeechStopped, ToolCall, ToolCallEvent,
                    ToolDelivery, ToolResult, TrialPolicy, Usage, UsageUpdate, text_of)
from ..auth import PROFILE_FIELDS, validate_auth
from . import openai as realtime
from .openai import OpenAIRealtimeSession, check_endpoint, classify_error, wire_tool

PROTOCOL = "grok"
OFFICIAL_URL = "wss://api.x.ai/v1/realtime?model={model}"
OFFICIAL_HOST = "api.x.ai"
KEY_ENV = "XAI_API_KEY"
DEFAULT_MODEL, DEFAULT_VOICE = "grok-voice-latest", "Ara"
TURN_DETECTION = {"type": "server_vad", "threshold": 0.85, "silence_duration_ms": 500, "prefix_padding_ms": 333}
PAGE_CHANNELS = ("user_item", "instructions")
SETUP_TIMEOUT_S = 30.0
ACK_WAIT_S = 5.0  # longest wait for the server to confirm a history edit or a tool output
CLOSE_DRAIN_S = 2.0  # how long close() keeps reading for the usage of responses that are still open
QUOTA_HTTP_STATUSES = (401, 402, 403)
SECONDS_FIELDS = ("output_audio_seconds", "billable_audio_seconds")
BILLABLE = "billable_audio_seconds"  # a running total of the session, not a per-response amount
REQUEST_ID = "dcx_x{n}"
VAD_ITEM_ID = "grok-vad-{n}"
# Requests that carry a client event id, so that an untyped error can be tied to one of them.
IDENTIFIED_REQUESTS = frozenset({"input_audio_buffer.append", "conversation.item.create", "conversation.item.delete",
                                 "conversation.item.truncate", "response.cancel", "response.create"})
# Requests whose refusal means the model did not get what the trial needs.
REQUIRED_REQUESTS = frozenset({"input_audio_buffer.append", "conversation.item.create", "response.create"})
REFUSAL_CODES = frozenset({"model_refusal", "refusal", "content_filter"})
MODEL_CALL_CODES = frozenset({"invalid_tool_choice", "invalid_function_call"})
ACCOUNT_ERROR = re.compile(
    r"\b(401|402|403|unauthenticated|unauthorized|forbidden|auth|authentication|authorization|"
    r"permission denied|permission error|(?:invalid|incorrect|expired) (?:api )?key|"
    r"api key (?:invalid|expired)|insufficient (?:funds|credits?)|payment required|out of credits)\b")
RATE_ERROR = re.compile(
    r"\b(429|rate ?limit\w*|rate exceeded|per min(?:ute)?|too many requests|resource exhausted|throttl\w*)\b"
    r"|/min(?:ute)?\b")
SERVER_ERROR = re.compile(
    r"\b(5\d\d|internal(?: server)? error|server error|api error|service unavailable|"
    r"bad gateway|gateway timeout|time limit|session (?:duration |time )?(?:limit|expired|exceeded|timeout)|"
    r"too many (?:active |concurrent )?sessions|(?:maximum|max|concurrent) sessions?)\b")
SCORED_REFUSALS = re.compile(r"invalid[ _-](?:tool|function)|tool[ _-]choice|unknown (?:function|tool)"
                             r"|truncat|response\.cancel|conversation\.item\.delete")

INFO = SessionInfo(
    protocol=PROTOCOL, audio_in=realtime.INFO.audio_in, audio_out_rate=realtime.SAMPLE_RATE,
    turn_detection="server", interruption="truncate", continuation="explicit", output_items="server",
    output_end="item_done", speech_text="with_item", observation_edit="fold", initial_observation_channel="item",
    usage_unit="seconds",
    policy=TrialPolicy(malformed_call_limit=1, late_failure_overrides_outcome=True, queued_barge="cancel"))


def validate_profile(profile: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for a model profile this protocol cannot run."""
    allowed = {"protocol", "model", "endpoint", "output_voice", "page", *PROFILE_FIELDS}
    if set(profile) - allowed or "model" not in profile:
        raise ValueError(f"invalid {PROTOCOL} fields. Required: ['model', 'protocol']. Optional: "
                         f"{sorted(allowed - {'model', 'protocol'})}")
    if "endpoint" in profile:
        check_endpoint(profile["endpoint"])
    if profile.get("page", PAGE_CHANNELS[0]) not in PAGE_CHANNELS:
        raise ValueError(f"page must be one of {PAGE_CHANNELS}")
    validate_auth(profile)


def create(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
           playback_probe: PlaybackProbe | None = None, **options: Any) -> "GrokSession":
    """The session for a model profile."""
    return GrokSession(profile, frame_log=frame_log, playback_probe=playback_probe, **options)


def normalize_error(value: Any) -> dict[str, Any]:
    """An error object with a canonical ``type`` (``insufficient_quota``, ``rate_limit_exceeded``,
    ``server_error``) when its codes or message say so; the wire code and message are kept."""
    err = dict(value) if isinstance(value, dict) else {"message": str(value)}

    def words_in(fields: tuple[str, ...]) -> str:
        text = " ".join(str(err.get(k, "")) for k in fields)
        return re.sub(r"[_-]+", " ", re.sub(r"([a-z])([A-Z])", r"\1 \2", text)).casefold()

    structured = words_in(("code", "type", "status", "status_code"))
    if ACCOUNT_ERROR.search(structured) or "permission" in structured.split():
        err["type"] = "insufficient_quota"
        return err
    fields: tuple[str, ...] = ("code", "type", "status", "status_code", "reason", "message")
    codes = {str(err.get(k, "")).casefold() for k in ("code", "type")}
    if codes & (REFUSAL_CODES | MODEL_CALL_CODES):
        fields = ("status", "status_code", "reason")  # a model error's prose may quote, say, a tool named "403"
    words = words_in(fields)
    if RATE_ERROR.search(words):
        err["type"] = "rate_limit_exceeded"
        if str(err.get("code")) in realtime.QUOTA_ERRORS:  # the classifier gives these wire codes precedence
            err["provider_code"] = err.pop("code")
    elif ACCOUNT_ERROR.search(words) or re.search(r"\bquota\b", words):
        err["type"] = "insufficient_quota"
    elif SERVER_ERROR.search(words):
        err["type"] = "server_error"
    return err


class GrokSession(OpenAIRealtimeSession):
    """A Grok Voice session (module docstring)."""

    info = INFO
    key_env = KEY_ENV
    prices = None
    quota_http_statuses = QUOTA_HTTP_STATUSES

    def __init__(self, profile: Mapping[str, Any], **kwargs: Any):
        validate_profile({"protocol": PROTOCOL, **profile})
        endpoint = profile.get("endpoint")
        url = endpoint + "?" + urlencode({"model": "{model}"}, safe="{}") if endpoint else OFFICIAL_URL
        super().__init__(profile["model"], profile.get("output_voice", DEFAULT_VOICE), url=url,
                         auth={k: profile[k] for k in PROFILE_FIELDS if k in profile}, **kwargs)
        self.requested_model, self.requested_voice = self.model, self.voice
        self.page = profile.get("page", PAGE_CHANNELS[0])
        self.warnings: list[str] = []
        if (urlsplit(self.url).hostname or "") != OFFICIAL_HOST:
            self.warnings.append(f"endpoint host is not {OFFICIAL_HOST}: the key and the trial's data are sent "
                                 "to it")
        self._requests: dict[str, str] = {}  # client event id -> request type
        self._awaiting_response = False
        self._output_acks: dict[str, asyncio.Future] = {}  # call_id -> server item id of its output
        self._fold: tuple[str, str, str | None, asyncio.Future] | None = None  # the history edit in progress
        self._notices: list[Notice] = []
        self._vad_items: dict[Any, str] = {}
        self._n_vad = 0
        self._seconds: dict[str, dict[str, float]] = {}  # response id -> seconds fields
        self._unattributed: dict[str, float] = {}
        self._unattributed_completions = 0
        self._created: set[str] = set()
        self._failure: SessionError | None = None  # the most recent provider failure seen in any frame
        self._opened_at: float | None = None
        self._closed_at: float | None = None
        self.fold_failures = 0

    # ------------------------------------------------------------------ setup
    def _transport_options(self) -> dict[str, Any]:
        return {"refuse_redirects": True}

    def session_payload(self, config: SessionConfig) -> dict[str, Any]:
        pcm = {"type": "audio/pcm", "rate": realtime.SAMPLE_RATE}
        instructions = config.instructions
        if self.page == "instructions" and config.initial_observation is not None:
            instructions += "\n\n" + self.scrub(text_of(config.initial_observation.content))
        return {"instructions": instructions, "voice": self.voice, "turn_detection": dict(TURN_DETECTION),
                "input_audio_transcription": {},
                "audio": {"input": {"format": dict(pcm)}, "output": {"format": dict(pcm)}}, "tools": self._tools}

    def _check_echo(self, session: Mapping[str, Any]) -> None:
        audio = session.get("audio") or {}
        for side in ("input", "output"):
            channel = audio.get(side) or {}
            if channel.get("transport") != "json":
                raise SessionError(f"Grok session did not negotiate JSON {side} transport", "infra", where="setup")
            fmt = channel.get("format") or {}
            if fmt.get("type") != "audio/pcm" or fmt.get("rate") != realtime.SAMPLE_RATE:
                raise SessionError(f"Grok session did not negotiate 24 kHz PCM {side}", "infra", where="setup")
        vad = session.get("turn_detection") or audio["input"].get("turn_detection") or {}
        tools = [t.get("function", t) for t in session.get("tools") or [] if t.get("type") == "function"]
        schemas = {t.get("name"): t.get("parameters") for t in tools}
        if (vad.get("type") != "server_vad" or len(session.get("tools") or []) != len(self._tools)
                or schemas != {t["name"]: t["parameters"] for t in self._tools}):
            raise SessionError("Grok session did not negotiate server VAD and the requested tools", "infra",
                               where="setup")
        self.model, self.voice = session.get("model"), session.get("voice") or audio["output"].get("voice")
        if not self.model or not self.voice:
            raise SessionError("Grok session did not report model and voice", "infra", where="setup")
        self.turn_detection = vad

    async def start(self, config: SessionConfig) -> SessionRecord:
        for message in self.warnings:
            warnings.warn(message, stacklevel=2)
        self._opened_at = time.monotonic()
        return await super().start(config)

    async def _configure(self, config: SessionConfig) -> SessionRecord:
        self._tools = self._scrubbed(self._tools)
        try:
            return await asyncio.wait_for(self._configure_session(config), SETUP_TIMEOUT_S)
        except asyncio.TimeoutError:
            raise SessionError("Grok session setup timed out", "infra", where="setup") from None

    async def _configure_session(self, config: SessionConfig) -> SessionRecord:
        await self._expect(("session.created",))
        await self._send({"type": "session.update", "session": self.session_payload(config)})
        echo = (await self._expect(("session.updated",)))["session"]
        self._check_echo(echo)
        if config.initial_observation is not None and self.page == "user_item":
            await self._create_start_page(config.initial_observation)
        session = {k: echo[k] for k in ("audio", "reasoning", "instructions", "input_audio_transcription")
                   if k in echo}
        return SessionRecord(
            model=self.model, voice=self.voice, endpoint=self.url, session_echo=session,
            tools=tuple(t.get("function", t).get("name") for t in echo.get("tools") or []
                        if t.get("type") == "function"),
            notes={"provider": PROTOCOL, "requested_model": self.requested_model,
                   "requested_voice": self.requested_voice, "page": self.page, "pricing": None,
                   "turn_detection": self.turn_detection, "warnings": list(self.warnings)})

    async def _create_start_page(self, observation: Observation) -> None:
        """Create the start observation item and adopt the id the server gave it."""
        requested = realtime.START_PAGE_ID
        text = self.scrub(text_of(observation.content))
        await self._send({"type": "conversation.item.create", "item": {
            "type": "message", "role": "user", "id": requested, "content": [{"type": "input_text", "text": text}]}})
        while True:  # only this create is outstanding, and no audio has been sent yet
            item = (await self._expect(("conversation.item.added", "conversation.item.created"))).get("item") or {}
            content = item.get("content") or []
            texts = [part["text"] for part in content if isinstance(part.get("text"), str)]
            if item.get("id") == requested:
                break
            if (item.get("id") and item.get("type", "message") == "message" and item.get("role") == "user"
                    and all(part.get("type") in ("input_text", "text") for part in content)
                    and texts and "".join(texts) == text):
                break
        self._page_item = item["id"]
        ack = {"requested_id": requested, "acknowledged_id": item["id"]}
        if texts or item.get("content") == []:
            ack["content_length"] = sum(map(len, texts))
        self._notices.append(Notice(time.monotonic(), name="start_page_ack", data=ack))

    # ------------------------------------------------------------------ requests
    async def _send(self, event: Mapping[str, Any]) -> None:
        kind, item = event["type"], event.get("item") or {}
        if kind in IDENTIFIED_REQUESTS:
            request_id = event.get("event_id") or REQUEST_ID.format(n=len(self._requests) + 1)
            event = {**event, "event_id": request_id}
            self._requests[request_id] = kind
            if kind == "response.create":
                self._awaiting_response = True
            if (item.get("type") == "function_call_output" and "previous_item_id" not in event
                    and self._config.observations.marker in item.get("output", "")):
                self._output_acks[item["call_id"]] = asyncio.get_running_loop().create_future()
        await super()._send(event)

    async def _edit_history(self, event: Mapping[str, Any]) -> Any:
        """Send one history edit and wait for the server to confirm it. False: the server refused it."""
        item = event.get("item") or {}
        request_id = REQUEST_ID.format(n=len(self._requests) + 1)
        future = asyncio.get_running_loop().create_future()
        self._fold = request_id, event.get("item_id") or item["id"], item.get("call_id"), future
        try:
            await self._send({**event, "event_id": request_id})
            return await asyncio.wait_for(future, ACK_WAIT_S)
        except asyncio.TimeoutError:
            raise SessionError("Grok history edit was not acknowledged", "infra", where="send") from None
        finally:
            self._fold = None

    async def tool_result(self, result: ToolResult, observation: Observation | None = None) -> ToolDelivery:
        policy = self._config.observations
        output = self.scrub(text_of(result.content))
        carries_observation = policy.marker in output
        if carries_observation:
            if self._page_item and policy.drop_initial:
                await self._edit_history({"type": "conversation.item.delete", "item_id": self._page_item})
                self._page_item = None
            for _, call_item, call_id, text in self._snapshots:
                ack = self._output_acks[call_id]  # stays registered so that the receiver can resolve it
                try:
                    old = await asyncio.wait_for(ack, ACK_WAIT_S)
                except asyncio.TimeoutError:
                    raise SessionError("Grok tool output was not acknowledged", "infra", where="send") from None
                finally:
                    del self._output_acks[call_id]
                if await self._edit_history({"type": "conversation.item.delete", "item_id": old}):
                    await self._edit_history({
                        "type": "conversation.item.create", "previous_item_id": call_item,
                        "item": {"type": "function_call_output", "id": old + realtime.FOLDED_SUFFIX,
                                 "call_id": call_id,
                                 "output": text.split(policy.marker)[0].rstrip() + "\n" + policy.folded_text}})
            self._snapshots.clear()
        self._n_outputs += 1
        item_id = realtime.OUTPUT_ID.format(n=self._n_outputs)
        if carries_observation:
            self._snapshots.append((item_id, self._call_items.get(result.call_id), result.call_id, output))
        await self._send({"type": "conversation.item.create", "item": {
            "type": "function_call_output", "id": item_id, "call_id": result.call_id, "output": output}})
        return "sent"

    # ------------------------------------------------------------------ frames
    def decode(self, raw: str | bytes) -> dict[str, Any]:
        """Validate one frame and bring it to the reference form: normalised errors, usage inside the
        response, reference event names. Acknowledgements of history edits are resolved here."""
        if isinstance(raw, bytes):
            raise SessionError("Grok sent a binary WebSocket frame on the JSON transport", "infra")
        try:
            event = json.loads(raw)
        except ValueError:
            raise SessionError("Grok sent invalid JSON", "infra") from None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise SessionError("Grok sent a JSON event without a type", "infra")
        ev = _without_credentials(realtime._scrub_values(event, self._key))
        kind = ev["type"]
        if kind == "error":
            self._decode_error(ev)
        elif kind in ("conversation.item.added", "conversation.item.created"):
            item = ev.get("item") or {}
            if item.get("type") == "function_call_output" and item.get("id"):
                call_id = item.get("call_id")
                future = self._fold[3] if self._fold and self._fold[2] == call_id else self._output_acks.get(call_id)
                if future is not None and not future.done():
                    future.set_result(item["id"])
        elif kind == "conversation.item.deleted" and self._fold and self._fold[2] is None:
            if ev.get("item_id") == self._fold[1] and not self._fold[3].done():
                self._fold[3].set_result(True)
        elif kind == "response.created":
            self._awaiting_response = False
            self._created.add(ev["response"]["id"])
        elif kind == "response.audio.delta":
            ev["type"] = "response.output_audio.delta"
        elif kind == "response.done":
            self._decode_response_done(ev)
        return ev

    def _decode_error(self, ev: dict[str, Any]) -> None:
        payload = ev.get("error", {})
        outer = {k: ev[k] for k in ("code", "status", "status_code", "reason", "message") if k in ev}
        err = normalize_error(outer | (payload if isinstance(payload, dict) else {"message": str(payload)}))
        request_id = next((i for i in (err.get("event_id"), ev.get("event_id")) if i in self._requests), None)
        if request_id:
            err["event_id"] = request_id
        elif err.get("event_id") is not None:
            err["event_id"] = str(err["event_id"])
        message = str(err.get("message", ""))
        ev["error"] = err
        if self._fold and not classify_error(err):
            fold_id, item_id, call_id, future = self._fold
            # Some errors name the missing item only in their message.
            by_item = not request_id and (message == "Item not found: " + item_id or err.get("item_id") == item_id)
            if (request_id == fold_id or by_item) and not future.done():
                future.set_result(False)
                self.fold_failures += 1
                self._notices.append(Notice(time.monotonic(), name="fold_failure", data={
                    "operation": self._requests[fold_id], "item_id": item_id, "call_id": call_id,
                    "event_id": fold_id, "message": message}))
                return
        operation = self._requests.get(request_id)
        if not classify_error(err):
            # An error may name only a server event. A refusal that can be identified as the model's, or as an
            # optional playback edit, is scored; an unidentified one cannot show that the trial's input arrived.
            description = " ".join(str(err.get(k, "")) for k in ("code", "type", "reason", "message")).casefold()
            refusal = any(str(err.get(k, "")).casefold() in REFUSAL_CODES for k in ("code", "type"))
            if refusal and operation == "response.create":
                self._awaiting_response = False
            scored = refusal or SCORED_REFUSALS.search(description)
            required = operation in REQUIRED_REQUESTS
            if (required and not (operation == "response.create" and refusal)) or (not operation and not scored):
                err["type"] = "api_error"
        self._remember(err, "error")

    def _decode_response_done(self, ev: dict[str, Any]) -> None:
        resp = ev["response"]
        details = resp.get("status_details") or {}
        details = details if isinstance(details, dict) else {"reason": details}
        error = details.get("error") or resp.get("error") or ev.get("error") or {}
        error = error if isinstance(error, dict) else {"message": error}
        cause = {k: v for k, v in details.items() if k != "error"}
        cause.setdefault("reason", resp.get("reason", ev.get("reason")))
        err = normalize_error({**cause, **error})
        if resp.get("status") == "failed" or classify_error(err):
            resp["status_details"] = {**details, "error": err}
            self._remember(err, "response.done")
        usage = ev.get("usage") or {}
        resp["usage"] = {k: usage[k] for k in SECONDS_FIELDS if usage.get(k) is not None}

    def _remember(self, err: Mapping[str, Any], where: str) -> None:
        kind = classify_error(err)
        if kind:
            limit = realtime.rate_limit_info(err, where) if kind != "quota" else None
            self._failure = SessionError(self.scrub(str(dict(err))), kind, where="receive", code=err.get("code"),
                                         details={"rate_limit": limit} if limit else None)

    # ------------------------------------------------------------------ events
    def _decode(self, ev: Mapping[str, Any]) -> list[AgentEvent]:
        out: list[AgentEvent] = list(self._notices)
        self._notices.clear()
        kind, t = ev["type"], time.monotonic()
        if kind == "input_audio_buffer.speech_started":
            self._n_vad += 1
            self._vad_items[ev.get("item_id")] = VAD_ITEM_ID.format(n=self._n_vad)
            return out + [SpeechStarted(t, item_id=self._vad_items[ev.get("item_id")],
                                        audio_ms=ev.get("audio_start_ms"))]
        if kind == "input_audio_buffer.speech_stopped":
            return out + [SpeechStopped(t, item_id=self._vad_items.pop(ev.get("item_id"), None),
                                        audio_ms=ev.get("audio_end_ms"))]
        if kind == "input_audio_buffer.committed":
            return out + [Notice(t, name="input_audio_buffer_committed", data={
                "item_id": ev.get("item_id"), "previous_item_id": ev.get("previous_item_id"),
                "event_id": ev.get("event_id")})]
        if kind == "response.done" and not ev["response"].get("id"):
            self._add_seconds(None, ev["response"].get("usage") or {})
            return out + [UsageUpdate(t, usage=Usage(seconds=dict(ev["response"]["usage"]),
                                                     raw=ev["response"]["usage"]))]
        return out + super()._decode(ev)

    def _item_done(self, t: float, ev: Mapping[str, Any]) -> list[AgentEvent]:
        item = ev["item"]
        if item.get("type") == "function_call" and item.get("status") == "completed":
            missing = next((key for key in ("call_id", "name", "id")
                            if not isinstance(item.get(key), str) or not item[key]), None)
            if missing:
                return [ToolCallEvent(t, call=ToolCall(
                    call_id=item.get("call_id"), name=item.get("name"), arguments=item.get("arguments"),
                    response_id=ev.get("response_id"), item_id=item.get("id"),
                    malformed=f"missing function {missing}", answerable=False))]
            # A JSON escape in an argument can hide the key from the scrubbing of the frame.
            arguments = item.get("arguments") or "{}"
            try:
                parsed = json.loads(arguments)
            except (TypeError, ValueError):
                parsed = None
            else:
                safe = self._scrubbed(parsed)
                if safe != parsed:
                    ev = {**ev, "item": {**item, "arguments": json.dumps(safe, ensure_ascii=False)}}
        return super()._item_done(t, ev)

    def _response_done(self, t: float, resp: Mapping[str, Any]) -> ResponseDone:
        raw = resp.get("usage") or {}
        self._add_seconds(resp.get("id"), raw)
        done = super()._response_done(t, {**resp, "usage": {}})
        failure = done.failure
        err = ((done.details or {}).get("error") or {}) if isinstance(done.details, Mapping) else {}
        kind = classify_error(err)
        if failure is None and kind:  # a provider failure reported on a response that did not fail
            limit = realtime.rate_limit_info(err, "response.done")
            failure = SessionError(self.scrub(str(dict(err))), kind, where="response", code=err.get("code"),
                                   details={"rate_limit": limit} if limit else None)
        return ResponseDone(t, response_id=done.response_id, status=done.status,
                            usage=Usage(seconds=dict(raw), raw=raw), output_items=done.output_items,
                            error=done.error, failure=failure, details=done.details)

    # ------------------------------------------------------------------ usage and close
    def _add_seconds(self, response_id: str | None, usage: Mapping[str, Any]) -> None:
        output = "output_audio_seconds"
        if response_id:
            row = self._seconds.setdefault(response_id, {})
            if output in usage:
                row[output] = usage[output]
        else:
            self._unattributed_completions += 1
            row = self._unattributed
            if output in usage:
                row["unattributed_" + output] = row.get("unattributed_" + output, 0) + usage[output]
        if BILLABLE in usage:
            row[BILLABLE] = max(row.get(BILLABLE, 0), usage[BILLABLE])

    def usage(self) -> Usage:
        """The session's usage so far: seconds by field, and whether every response reported its own."""
        totals = dict(self._unattributed)
        for row in self._seconds.values():
            for name, seconds in row.items():
                totals[name] = max(totals.get(name, 0), seconds) if name == BILLABLE else totals.get(name, 0) + seconds
        complete = (bool(self._seconds) and not self._unattributed_completions and not self._awaiting_response
                    and self._created <= self._seconds.keys()
                    and all("output_audio_seconds" in row for row in self._seconds.values()))
        return Usage(seconds={k: round(v, 6) for k, v in totals.items()}, complete=complete)

    def connection_seconds(self) -> float | None:
        if self._opened_at is None:
            return None
        return (self._closed_at or time.monotonic()) - self._opened_at

    async def close(self) -> Usage:
        """Read what still arrives for a moment (the usage of a response cancelled at the end), close the
        socket and return the usage. Raises a provider failure seen in any frame of the session."""
        if self._transport is not None:
            try:
                await asyncio.wait_for(self._drain(), CLOSE_DRAIN_S)
            except asyncio.TimeoutError:
                pass
            finally:
                await self._transport.close()
                self._closed_at = time.monotonic()
        if self._failure is not None:
            raise SessionError(str(self._failure), self._failure.kind, where="close", code=self._failure.code,
                               details=self._failure.details)
        return self.usage()

    async def _drain(self) -> None:
        while self._failure is None and (ev := await self._receive()) is not None:
            if ev["type"] == "response.done":
                self._add_seconds(ev["response"].get("id"), ev["response"].get("usage") or {})


def _without_credentials(value: Any) -> Any:
    """``value`` without any ``authorization`` field."""
    if isinstance(value, dict):
        return {k: _without_credentials(v) for k, v in value.items()
                if not (isinstance(k, str) and k.lower() == "authorization")}
    if isinstance(value, list):
        return [_without_credentials(v) for v in value]
    return value


__all__ = ["GrokSession", "INFO", "PROTOCOL", "create", "normalize_error", "validate_profile", "wire_tool"]
