"""Qwen Audio Live on DashScope: one continuous duplex audio session with client-side tools.

The service takes a continuous microphone stream and sends back a continuous output stream; there are no
responses, no output items and no voice activity events on the wire. What the session reports instead:

* Output audio is emitted as it arrives, without item ids (``output_items="stream"``). The benchmark cuts the
  stream into voice runs, gives each a response of its own and attributes the output transcript to the runs by
  stream position once playback is over (``speech_text="at_end"``).
* Every completed function call gets a response of its own (``qwen_tool/<n>``), started and ended when the call
  arrives. The model continues by itself after a tool result (``continuation="auto"``).
* The input transcript is reported as it arrives, in segments: fragments that follow each other without
  another server frame in between, with the same start position and no more than 0.5 s apart, are one segment.
  Positions are on the session's clock, which starts when ``session.updated`` arrives. The session reports no
  start or end of user speech.
* Every server frame is also reported as a ``server_frame`` notice, because the service documents no other
  evidence of what it heard and said.
* The completion tool is answered (``Task completion recorded.``) so that the model can say goodbye; the trial
  ends a fixed grace time later.

Model profile fields: ``model`` (the model the session asks for; the service model is part of the URL);
``host`` (the DashScope workspace host name) or ``endpoint`` (the ``wss://`` URL of a compatible server);
optional ``output_voice``, ``page`` (``instructions``: the start observation is appended to the instructions;
``user_item``: it is a user item), ``delegation`` (``client``: the model hands tasks to the client's tools;
``none``) and the authentication fields of :mod:`duplexcua.agents.auth`. The key is read from
``DASHSCOPE_API_KEY``.
"""
from __future__ import annotations

import asyncio
import base64
import json
import math
import time
from dataclasses import replace
from typing import Any, AsyncIterator, Callable, Mapping

from ...api import (AgentEvent, AudioFormat, AudioOut, ClockAnchor, FrameLog, InputTranscript, ModelError, Notice,
                    Observation, OutputTranscript, PlaybackProbe, ProviderError, ResponseDone, ResponseStarted,
                    SessionClosed, SessionConfig, SessionError, SessionInfo, SessionRecord, ToolCall, ToolCallEvent,
                    ToolDelivery, ToolResult, TrialPolicy, Usage, text_of)
from .dashscope import (CLOSE_WAIT_S, FRAME_MS, INPUT_RATE, MIN_GAP_MS, OUTPUT_RATE, SETUP_WAIT_S, DashScopeSession,
                        SetupContentDecision, require_object, require_string, validate_error)
from .dashscope import validate_profile as validate_dashscope_profile
from .openai import wire_tool

PROTOCOL = "qwen_live"
SERVICE_MODEL = "qwen-audio-3.1-live"
DEFAULT_MODEL, DEFAULT_VOICE = "qwen-audio-4.0-realtime-preview", "yunshu"
PATH = "/api-ws/v1/live?model=" + SERVICE_MODEL
PRICE_CNY_PER_S = 0.005177
MIN_BILLABLE_S = 3.0
PAGE_SEPARATOR = "\n\n--------\n"
EVENT_ID = "qwen_live_{n}"
TOOL_RESPONSE_ID = "qwen_tool/{n}"
FINISH_REPLY = "Task completion recorded."
FINISH_GRACE_S = 5.0
INPUT_SEGMENT_ID = "qwen_segment/{n}"
INPUT_SEGMENT_GAP_S = 0.5
TRANSCRIPT_ANCHOR = "session_updated"  # transcript positions count from the arrival of session.updated
VOICE_RESPONSE_PREFIX = "qwen_voice"
# How the benchmark cuts the output stream into voice runs: a run needs a packet with this peak, and ends after
# this long without one. Fragments of the output transcript carry the stream position of their own audio.
STREAM_OPTIONS = {"gap_s": 0.5, "peak_min": 0.02, "transcript_lead_ms": 0, "response_prefix": VOICE_RESPONSE_PREFIX}
MALFORMED_CALL = "invalid function call"
MALFORMED_CALL_REPLY = "Invalid action, please try again. (invalid function call)"
DELEGATION_MODES = ("client", "none")
CLOSE_REASONS = ("close_requested", "expired", "content", "remote_hangup", "connection_lost")
INPUT_TRANSCRIPT, OUTPUT_TRANSCRIPT = "session.input_transcript.delta", "session.output_transcript.delta"
OUTPUT_AUDIO = "session.output_audio.delta"
WRAPPERS = ("response.event", "session.event")
SERVER_EVENTS = frozenset("""
session.created session.updated session.input_transcript.delta session.output_transcript.delta
session.output_audio.delta session.event session.delegation.created response.event session.usage.updated
session.closed session.input_audio.muted session.input_audio.unmuted error
""".split())

INFO = SessionInfo(
    protocol=PROTOCOL, audio_in=AudioFormat(INPUT_RATE, FRAME_MS, MIN_GAP_MS), audio_out_rate=OUTPUT_RATE,
    turn_detection="transcript", interruption="local", continuation="auto", output_items="stream",
    output_end="item_done", speech_text="at_end", input_timing="session", observation_edit="none",
    initial_observation_channel="instructions", usage_unit="seconds",
    policy=TrialPolicy(cancel_at_end=False, connection_budget=True, connection_budget_check="tick",
                       screenshots="hash_only", late_failure_overrides_outcome=True, rate_limit_stops_run=True,
                       quiet_after_tool_result=True, malformed_call_limit=3, malformed_call_reply=MALFORMED_CALL_REPLY,
                       speak_turn_opens_on="voice_audio", finish_reply=FINISH_REPLY, finish_grace_s=FINISH_GRACE_S,
                       finish_drain="none", ask_window_speech_end="playback"))


def validate_profile(profile: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for a model profile this protocol cannot run."""
    validate_dashscope_profile(profile, PROTOCOL, optional=("delegation",))
    if profile.get("delegation", DELEGATION_MODES[0]) not in DELEGATION_MODES:
        raise ValueError(f"delegation must be one of {DELEGATION_MODES}")


def create(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
           playback_probe: PlaybackProbe | None = None, **options: Any) -> "QwenLiveSession":
    """The session for a model profile."""
    return QwenLiveSession(profile, frame_log=frame_log, playback_probe=playback_probe, **options)


def check_echo(expected: Any, resolved: Any, path: str = "session") -> tuple[list[str], list[str]]:
    """Compare a requested session with the server's echo: ``(missing, contradictory)`` field paths. A field
    the server does not echo stays unknown; only a contradiction invalidates the setup. Tools are compared by
    name, in any order, and their parameter schemas as a whole."""
    missing: list[str] = []
    different: list[str] = []
    if path.endswith(".parameters"):
        return [], [path] if expected != resolved else []
    if isinstance(expected, dict) and isinstance(resolved, dict):
        for key, value in expected.items():
            name = path + "." + key
            if key not in resolved:
                missing.append(name)
            else:
                a, b = check_echo(value, resolved[key], name)
                missing.extend(a)
                different.extend(b)
    elif isinstance(expected, list) and isinstance(resolved, list):
        named = all(isinstance(x, dict) and "name" in x for x in expected + resolved)
        if named and len({x["name"] for x in resolved}) == len(resolved):
            if {x["name"] for x in expected} != {x["name"] for x in resolved}:
                return [], [path]
            return check_echo({x["name"]: x for x in expected}, {x["name"]: x for x in resolved}, path)
        if expected != resolved:
            different.append(path)
    elif expected != resolved:
        different.append(path)
    return missing, different


def completed_call(frame: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The function-call item of a frame that announces a completed foreground call, else None."""
    if frame.get("type") != "session.event":
        return None
    inner = frame.get("event") or {}
    item = inner.get("item") or {}
    if (inner.get("type") in ("response.output_item.added", "response.output_item.done")
            and item.get("type") == "function_call"
            and (inner["type"].endswith(".done") or item.get("status") == "completed")):
        return item
    return None


def is_failure(ev: Mapping[str, Any]) -> bool:
    """Whether a frame reports a failure: an error frame, or a wrapped event that failed."""
    if ev["type"] in WRAPPERS:
        inner = ev["event"]
        response = inner.get("response") or {}
        details = response.get("status_details") or {}
        return (inner["type"] in ("error", "response.failed") or ev.get("status") == "failed"
                or inner.get("status") == "failed" or response.get("status") == "failed"
                or (isinstance(details, dict) and details.get("type") == "failed"))
    return ev["type"] == "error"


class QwenLiveSession(DashScopeSession):
    """A Qwen Audio Live session (module docstring)."""

    info = INFO
    stream_options = STREAM_OPTIONS
    label = "Qwen-Live"
    path = PATH
    audio_deltas = (OUTPUT_AUDIO,)
    server_events = SERVER_EVENTS

    def __init__(self, profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
                 playback_probe: PlaybackProbe | None = None, http_session: Callable[[], Any] | None = None):
        super().__init__(profile, frame_log=frame_log, playback_probe=playback_probe, http_session=http_session)
        self.voice = profile.get("output_voice", DEFAULT_VOICE)
        self.page = profile.get("page", "instructions")
        self.delegation = profile.get("delegation", DELEGATION_MODES[0])
        if self.page == "user_item":
            self.info = replace(INFO, initial_observation_channel="item")
        self._n_events = self._n_tool_responses = 0
        self._seen_calls: set[str] = set()
        self._usage: dict[str, Any] = {}  # the service's cumulative usage
        self._closed = self._final_usage = False
        self._first_append: float | None = None
        self._anchors: list[ClockAnchor] = []
        self._inbox: asyncio.Queue[Any] = asyncio.Queue()  # frames, failures and clock anchors, in arrival order
        self._setup_content: Mapping[str, Any] | None = None
        self._in_setup = True
        self._segment: tuple[float, float] | None = None  # (start position, arrival) of the open input segment
        self._n_segments = 0
        self.delegations: list[dict[str, Any]] = []

    def _event_id(self) -> str:
        self._n_events += 1
        return EVENT_ID.format(n=self._n_events)

    # ------------------------------------------------------------------ setup
    def session_payload(self, config: SessionConfig) -> dict[str, Any]:
        """The ``session`` object of ``session.update``."""
        instructions = self.scrub(config.instructions)
        if self.page == "instructions" and config.initial_observation is not None:
            instructions += PAGE_SEPARATOR + self.scrub(text_of(config.initial_observation.content))
        session = {"model": self.model, "voice": self.voice, "modalities": ["text", "audio"],
                   "input_audio_format": "pcm", "output_audio_format": "pcm", "turn_detection": {"type": "duplex"},
                   "instructions": instructions, "tools": [wire_tool(t) for t in config.tools]}
        if self.delegation == "client":
            session["delegation"] = {"type": "client"}
        return self._scrub_event(session)

    async def start(self, config: SessionConfig) -> SessionRecord:
        await self._connect()
        notes: dict[str, Any] = {}
        try:
            notes = await asyncio.wait_for(self._configure(config), SETUP_WAIT_S)
        except SetupContentDecision as decision:
            self._setup_content = decision.event
        except asyncio.TimeoutError:
            await self._abandon()
            raise SessionError(self.label + " setup timed out", "infra", where="setup") from None
        except SessionError:
            await self._abandon()
            raise
        self._in_setup = False
        return SessionRecord(
            model=self.scrub(self.model), voice=self.scrub(self.voice), endpoint=self.public_url(),
            session_echo=notes.pop("session_resolved", {}), tools=tuple(t.name for t in config.tools),
            notes={"service_model": SERVICE_MODEL, "page": self.page, "delegation": self.delegation,
                   "cny_per_second": PRICE_CNY_PER_S, "min_billable_s": MIN_BILLABLE_S, **notes,
                   **({"warnings": list(self.warnings)} if self.warnings else {})})

    async def _configure(self, config: SessionConfig) -> dict[str, Any]:
        await self._expect(("session.created",))
        payload = self.session_payload(config)
        await self._send({"type": "session.update", "event_id": self._event_id(), "session": payload})
        resolved = (await self._expect(("session.updated",)))["session"]
        missing, mismatch = check_echo(payload, resolved)
        if self.delegation == "none" and (resolved.get("delegation") or {}).get("type") not in (None, "none"):
            mismatch.append("session.delegation.type")
        if mismatch:
            raise SessionError("Qwen-Live contradictory session.updated: " + ", ".join(mismatch), "infra",
                               where="setup")
        if self.page == "user_item" and config.initial_observation is not None:
            text = self.scrub(text_of(config.initial_observation.content))
            await self._send({"type": "session.item.create", "event_id": self._event_id(), "item": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}})
        return {"session_resolved": resolved, "config_echo_missing": missing}

    # ------------------------------------------------------------------ audio in
    async def send_audio(self, frame: bytes) -> None:
        await self._send({"type": "session.input_audio.append", "audio": base64.b64encode(frame).decode()})
        if self._first_append is None:
            self._first_append = time.monotonic()
            self._inbox.put_nowait(ClockAnchor(self._first_append, name="first_audio_append"))

    # ------------------------------------------------------------------ validation and bookkeeping per frame
    def _validate(self, ev: dict[str, Any]) -> None:
        super()._validate(ev)
        kind = ev["type"]
        if kind == "session.updated" and "delegation" in ev["session"]:
            require_object(ev["session"], "delegation")
        elif kind == "session.closed":
            if ev.get("reason") not in CLOSE_REASONS:
                raise ValueError("invalid close reason")
            if "usage" in ev:
                require_object(ev, "usage")
        elif kind == "session.usage.updated":
            if "seconds" not in require_object(ev, "usage"):
                raise ValueError("missing usage.seconds")
        elif kind in WRAPPERS:
            _validate_wrapped(ev)
        elif kind == "session.delegation.created":
            require_string(ev, "delegation_id")
            offset = ev.get("offset_ms")
            if type(offset) not in (int, float) or not math.isfinite(offset) or offset < 0:
                raise ValueError("invalid delegation offset")

    def _meter(self, ev: dict[str, Any]) -> None:
        kind = ev["type"]
        if kind == "session.updated":
            self._anchors.append(ClockAnchor(time.monotonic(), name="session_updated"))
        if kind in ("session.closed", "session.usage.updated"):
            usage = ev.get("usage", {})
            closed = kind == "session.closed"
            if "seconds" in usage:
                seconds = usage["seconds"]
                if type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds < 0:
                    raise self._diagnostic("invalid cumulative usage.seconds")
                self._usage = dict(usage)
                self._final_usage = closed
            self._closed |= closed
        if kind in (INPUT_TRANSCRIPT, OUTPUT_TRANSCRIPT):
            if (not isinstance(ev.get("delta"), str)
                    or not all(type(ev.get(k)) in (int, float) and math.isfinite(ev[k]) for k in ("start_ms", "end_ms"))
                    or not 0 <= ev["start_ms"] <= ev["end_ms"]):
                raise self._diagnostic("malformed transcript delta")
        if kind in WRAPPERS and ev["event"]["type"] == "error":
            self.protocol_errors += 1
        if self._in_setup and kind in ("session.created", "session.updated"):
            # frames the setup consumes are part of the evidence too
            self._preclock.append((time.monotonic(), ev))

    def _is_error(self, ev: Mapping[str, Any]) -> bool:
        return is_failure(ev)

    # ------------------------------------------------------------------ events
    async def events(self) -> AsyncIterator[AgentEvent]:
        if self._setup_content is not None:
            yield ProviderError(time.monotonic(), data={"raw_event": dict(self._setup_content), "during": "setup"},
                                error=ModelError("content", ""))
            await asyncio.Event().wait()  # the trial ends on that event; nothing more is read
        for t, ev in sorted(self._preclock, key=lambda pair: pair[0]):
            for out in self._decode(t, ev):
                if isinstance(out, SessionError):
                    raise out
                yield out
        self._preclock.clear()
        # One reader fills the inbox, so that frames that arrived together are delivered without a pause
        # between them, and a clock anchor is reported when it happens, not with the next frame.
        reader = asyncio.ensure_future(self._read())
        try:
            while True:
                item = await self._inbox.get()
                if isinstance(item, ClockAnchor):
                    yield item
                    continue
                if isinstance(item, SessionError):
                    if item.kind == "protocol":
                        yield Notice(time.monotonic(), name="protocol_diagnostic", data={"error": str(item)})
                    raise item
                if item is None:
                    break
                for out in self._decode(*item):
                    if isinstance(out, SessionError):
                        raise out
                    yield out
        finally:
            reader.cancel()
        yield SessionClosed(time.monotonic(), reason=self.scrub(self._transport.closed or ""), by="server")

    async def _read(self) -> None:
        """Move frames from the socket to the inbox until it closes (None) or fails (the failure)."""
        while True:
            try:
                ev = await self._receive()
            except SessionError as exc:
                self._inbox.put_nowait(exc)
                return
            self._inbox.put_nowait(None if ev is None else (time.monotonic(), ev))
            if ev is None:
                return

    def _take_anchors(self) -> list[ClockAnchor]:
        anchors, self._anchors = self._anchors, []
        return anchors

    @staticmethod
    def _frame(ev: Mapping[str, Any]) -> dict[str, Any]:
        """A frame as it is reported: output audio by its size only."""
        if "pcm" not in ev:
            return dict(ev)
        return {**{k: v for k, v in ev.items() if k != "pcm"}, "delta": {"audio_bytes": len(ev["pcm"])}}

    def _decode(self, t: float, ev: dict[str, Any]) -> list[AgentEvent | SessionError]:
        """The events of one frame. A provider failure is the last element: it is raised once the events
        before it (the record of the frame) have been delivered."""
        kind = ev["type"]
        out: list[AgentEvent | SessionError] = list(self._take_anchors())
        frame = Notice(t, name="server_frame", data={"raw_event": self._frame(ev)})
        if kind != INPUT_TRANSCRIPT:
            self._segment = None  # any other frame ends the input segment
        if is_failure(ev):
            failure = self._failure(ev)
            return [*out, frame, failure if failure is not None else ProviderError(
                t, data={"raw_event": self._frame(ev)}, error=ModelError("content", ""))]
        item = completed_call(ev)
        if item is not None:
            return out + self._call(t, ev, item, frame)
        out.append(frame)
        if kind == OUTPUT_AUDIO:
            out.append(AudioOut(t, pcm=ev["pcm"], sample_rate=OUTPUT_RATE))
        elif kind == "session.delegation.created":
            summary = {k: ev.get(k) for k in ("delegation_id", "summary", "offset_ms")}
            self.delegations.append(summary)
            out.append(Notice(t, name="delegation_ignored", data=summary))
        elif kind == INPUT_TRANSCRIPT:
            segment = self._segment
            if segment is None or segment[0] != ev["start_ms"] or t - segment[1] > INPUT_SEGMENT_GAP_S:
                self._n_segments += 1
            self._segment = (ev["start_ms"], t)
            out.append(InputTranscript(t, item_id=INPUT_SEGMENT_ID.format(n=self._n_segments), text=ev["delta"],
                                       final=False, start_ms=round(ev["start_ms"]), end_ms=round(ev["end_ms"]),
                                       extra={"anchor": TRANSCRIPT_ANCHOR}))
        elif kind == OUTPUT_TRANSCRIPT:
            out.append(OutputTranscript(t, text=ev["delta"], final=False, start_ms=round(ev["start_ms"]),
                                        end_ms=round(ev["end_ms"])))
        elif kind == "session.closed":
            if ev.get("reason") == "content":
                out.append(ProviderError(t, data={"raw_event": dict(ev)}, error=ModelError("content", "")))
            else:
                out.append(SessionError("Qwen-Live session closed before the trial ended: " + str(ev.get("reason")),
                                        "infra"))
        elif kind not in SERVER_EVENTS:
            out.append(Notice(t, name="unknown_event", data={"event_type": kind}))
        return out

    def _call(self, t: float, ev: Mapping[str, Any], item: Mapping[str, Any], frame: Notice) -> list[AgentEvent]:
        """A completed foreground call: a response of its own around it, once per call id."""
        call_id = item.get("call_id")
        if not isinstance(call_id, str) or not call_id:
            raise self._diagnostic("foreground function call missing call_id")
        if call_id in self._seen_calls:
            return [frame]
        self._seen_calls.add(call_id)
        self._n_tool_responses += 1
        rid = TOOL_RESPONSE_ID.format(n=self._n_tool_responses)
        name, arguments = item.get("name"), item.get("arguments")
        try:
            usable = isinstance(json.loads(arguments), dict) and isinstance(name, str) and bool(name)
        except (TypeError, ValueError):
            usable = False
        call = ToolCall(call_id=call_id, name=name, arguments=arguments, response_id=rid,
                        malformed=None if usable else MALFORMED_CALL)
        return [ResponseStarted(t, response_id=rid, requested=False, kind="tools"),
                Notice(t, name="server_frame", data={**frame.data, "response_id": rid}),
                ToolCallEvent(t, call=call),
                ResponseDone(t, response_id=rid, status="completed",
                             extra={"call_id": call_id, "server_response_id": ev["event"].get("response_id")})]

    # ------------------------------------------------------------------ client actions
    async def tool_result(self, result: ToolResult, observation: Observation | None = None) -> ToolDelivery:
        await self._send({"type": "session.item.create", "event_id": self._event_id(), "item": {
            "type": "function_call_output", "call_id": result.call_id, "output": self.scrub(text_of(result.content))}})
        return "sent"

    def usage(self) -> Usage:
        """The session's usage so far: the service's cumulative seconds and the cost they stand for."""
        seconds = self._usage.get("seconds", 0)
        billed = self._connected_at is not None and (seconds > 0 or self._closed)
        return Usage(seconds={"session": seconds, "connection": round(self.connection_seconds(), 3)},
                     cost=round(max(seconds, MIN_BILLABLE_S) * PRICE_CNY_PER_S, 6) if billed else 0.0,
                     currency="CNY", complete=self._final_usage,
                     raw={"session_usage": dict(self._usage), "session_closed": self._closed,
                          "protocol_errors": self.protocol_errors, "unknown_server_events": dict(self.unknown_events),
                          "delegation_events": list(self.delegations)})

    async def close(self) -> Usage:
        """Ask the service to close the session, read its final usage (at most ``CLOSE_WAIT_S``), close the
        socket and return the usage. A provider failure seen at any time is raised once everything is closed,
        with the usage in ``details["usage"]``."""
        close_error = await self._shutdown()
        usage = self.usage()
        usage = replace(usage, raw={**usage.raw, "close_error": close_error})
        if self._late_failure is not None:
            failure = self._late_failure
            raise SessionError(str(failure), failure.kind, where="close", code=failure.code, status=failure.status,
                               details={**failure.details, "usage": usage})
        return usage

    async def _shutdown(self) -> str | None:
        close_error = None
        if self._transport is not None and not self._closed and self._transport.closed is None:
            try:
                await asyncio.wait_for(self._close_and_read(), CLOSE_WAIT_S)
            except (SessionError, asyncio.TimeoutError) as exc:
                close_error = self.scrub(f"{type(exc).__name__}: {exc}")
        return await self._close_socket() or close_error

    async def _close_and_read(self) -> None:
        await self._send({"type": "session.close", "event_id": self._event_id()})
        while not self._closed:
            ev = await self._receive()
            if ev is None:
                break
            if is_failure(ev):
                failure = self._failure(ev)
                if failure is not None:
                    raise failure


def _validate_wrapped(ev: dict[str, Any]) -> None:
    """A wrapped response or session event: its type, its item, and error details when it reports a failure."""
    inner = require_object(ev, "event")
    require_string(inner, "type")
    response = require_object(inner, "response") if "response" in inner else {}
    if "item" in inner or inner["type"] in ("response.output_item.added", "response.output_item.done"):
        require_string(require_object(inner, "item"), "type")
    status_details: dict[str, Any] = {}
    if response.get("status_details") is not None:
        if isinstance(response["status_details"], str):
            require_string(response, "status_details")
            response["status_details"] = {"reason": response["status_details"]}
        status_details = require_object(response, "status_details")
    has_error = False
    for obj in (ev, inner, response, status_details):
        if obj.get("error") is not None:
            validate_error(require_object(obj, "error"))
            has_error = True
    reason = status_details.get("reason")
    if is_failure(ev) and not has_error and not (isinstance(reason, str) and reason.strip()):
        if inner["type"] == "error" and ("code" in inner or "message" in inner):
            validate_error({k: inner.get(k) for k in ("code", "message")})
        else:
            raise ValueError("missing failure error details")
    item = completed_call(ev)
    if item is not None:
        require_string(item, "call_id")
