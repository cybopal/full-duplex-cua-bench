"""A delegating realtime session: a front voice model that talks, and a planner model that acts.

The client opens one WebSocket to the front model. The front model listens and speaks on a continuous audio
stream in each direction, and whenever something has to be done it *delegates*: the service starts a planner
response (a text model with the tools) and forwards that response's events over the same socket. The planner
issues the tool calls; the client returns their results and asks for the planner's next response. The two
models have separate instructions: the front model is told to narrate and to hand every task over, the planner
is told how to operate the tools and is given the start observation.

What the session reports:

* A delegation is announced (``ResponseAnnounced``) when the service creates it and becomes a response when the
  planner's response starts. Tool calls are announced when the planner emits them and issued for execution, as
  one batch, only when its response has completed; calls of a failed or incomplete response are never run.
* Output audio is one stream without items (``output_items="stream"``): the benchmark finds the voice runs in
  it. The output transcript arrives as fragments with stream positions and is attributed after playback.
* There are no voice activity events. The input transcript arrives as fragments with positions on the session
  clock; the session groups them into runs (``input_transcript.item_id``) and reports the user as speaking
  while a run is open. A run ends with the first other server frame (``transcript_split_rule="consecutive"``)
  or after ``transcript_gap_s`` without a fragment.
* The completion tool is answered, so that the front model can tell the user; the trial ends a grace time
  later, when the audio has played out.
* Frames are validated strictly. An event or status the protocol does not document is a provider failure of
  kind ``protocol``; among several failures of one session the account's counts first, then a rate limit.
* Usage is the cumulative billable seconds of the front model and the tokens of every planner response; the
  run is budgeted by connection time.

Model profile fields: ``model`` (the front model), ``planner`` (the planner model); optional ``endpoint`` (a
``wss://`` URL without query; default the official one), ``output_voice``, ``transcript_split_rule``
(``consecutive`` or ``gap``), ``transcript_gap_s``, ``voice_gap_s``, ``voice_peak_min`` and the authentication
fields of :mod:`duplexcua.agents.auth`. The key is read from ``OPENAI_API_KEY``. The session was developed
against one front model with one voice and two planners; other values are passed through with a warning.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import json
import math
import os
import re
import time
import warnings
from typing import Any, AsyncIterator, Callable, Mapping

from ...api import (AgentEvent, AudioFormat, AudioOut, ClockAnchor, FrameLog, InputTranscript, ModelError, Notice,
                    Observation, OutputTranscript, PlaybackProbe, ProviderError, ResponseAnnounced, ResponseDone,
                    ResponseStarted, SessionClosed, SessionConfig, SessionError, SessionInfo, SessionRecord,
                    SpeechStarted, SpeechStopped, ToolCall, ToolCallEvent, ToolDelivery, ToolResult, TrialPolicy,
                    Usage, UsageUpdate, text_of)
from ..auth import PROFILE_FIELDS, auth_headers, key_variable, validate_auth
from ..base import BaseSession
from ..transport import ConnectError, RedirectRefused, WebSocketTransport
from .openai import check_endpoint, classify_error, wire_tool

PROTOCOL = "delegating_realtime"
OFFICIAL_URL = "wss://api.openai.com/v1/live/sessions"
KEY_ENV = "OPENAI_API_KEY"
DEFAULT_MODEL, DEFAULT_VOICE = "gpt-live-1.1", "marin"
SAMPLE_RATE = 24000  # PCM16 mono, in and out
FRAME_MS = 100
SETUP_WAIT_S = 30.0
CLOSE_WAIT_S = 3.0
START_EVENT_ID = "event_start"
REQUEST_ID = "dcx_live_{n}"
PAGE_SEPARATOR = "\n\n--------\n"  # between the planner's instructions and the start observation
FINISH_REPLY = "Task completion recorded."
FINISH_SKIP_REPLY = "Task completion recorded; remaining browser call was not executed."
FINISH_GRACE_S = 8.0  # the front model speaks independently of the planner: give it time to announce the end
MALFORMED_CALL = "invalid function call"
MALFORMED_CALL_REPLY = "Invalid action, please try again. (invalid function call)"
# Input transcript runs.
SPLIT_RULES = ("consecutive", "gap")
TRANSCRIPT_GAP_S = 0.5
INPUT_RUN_ID = "live_segment_{n}"
INPUT_CLOCK_ANCHOR = "session_started"  # input transcript positions count from the arrival of session.started
# Voice runs of the output stream (see duplexcua.runner.output.stream).
VOICE_GAP_S = 0.5
VOICE_PEAK_MIN = 0.02
OUTPUT_TRANSCRIPT_LEAD_MS = 900  # the output transcript runs this far ahead of the audio it belongs to
VOICE_PREFIX = "live_voice"
# USD: the front model per minute of billable audio, the planner per 1M tokens.
FRONT_PRICE_PER_MIN = 0.05
PLANNER_PRICES = {"gpt-6-luna": {"input": 0.10, "cached": 0.01, "output": 0.50},
                  "gpt-6-astra": {"input": 10.0, "cached": 1.0, "output": 50.0}}
INPUT_TRANSCRIPT, OUTPUT_TRANSCRIPT = "session.input_transcript.delta", "session.output_transcript.delta"
OUTPUT_AUDIO = "session.output_audio.delta"
SERVER_EVENTS = frozenset({
    "session.started", "session.updated", "session.delegation.created", INPUT_TRANSCRIPT, OUTPUT_TRANSCRIPT,
    OUTPUT_AUDIO, "session.usage.updated", "session.closed", "response.event", "error"})
PLANNER_EVENTS = frozenset({
    "response.created", "response.output_text.delta", "response.output_item.done", "response.completed",
    "response.failed", "response.incomplete", "error", "response.queued", "response.in_progress",
    "response.output_item.added", "response.content_part.added", "response.content_part.done",
    "response.output_text.done", "response.function_call_arguments.delta", "response.function_call_arguments.done",
    "response.refusal.delta", "response.refusal.done", "response.reasoning_summary_part.added",
    "response.reasoning_summary_part.done", "response.reasoning_summary_text.delta",
    "response.reasoning_summary_text.done"})
PLANNER_ENDS = ("response.completed", "response.failed", "response.incomplete")
CLOSE_REASONS = ("close_requested", "expired", "content", "remote_hangup", "connection_lost")
# Reasons of a failed or incomplete planner response that are the model's own outcome.
MODEL_REASONS = frozenset({
    "max_output_tokens", "max_output_tokens_exceeded", "max_tokens", "content_filter", "content_policy_violation",
    "moderation", "moderation_error", "moderation_blocked", "content_filter_error", "content_policy_error",
    "content", "safety_violation", "refusal", "model_refusal"})
ACCOUNT_ERROR_CODES = ("invalid_api_key", "expired_secret_key", "authentication_error", "insufficient_quota",
                       "credit_balance_exhausted", "billing", "quota_exhausted", "permission_error")
RATE_ERROR = re.compile(r"rate ?limit|throttl|too many requests|\b429\b|concurren.*limit|"
                        r"quota.*per (?:minute|second)")
AUTH_ERROR = re.compile(r"auth(?:entication)? (?:failed|error|required)|unauthori[sz]ed|forbidden|"
                        r"permission denied|invalid api key|expired secret key")
ACCOUNT_TEXT = re.compile(r"insufficient (?:quota|credit)|balance|billing|authentication (?:failed|required)|"
                          r"invalid api key|expired secret key")
QUOTA_TEXT = re.compile(r"\bquota\b|unauthori[sz]ed|forbidden|api key")
TERMINAL_NAME = re.compile(r"done|complet|clos|fail|incomplete|cancel|expir|finish|terminat|abort|error|final")
HANDSHAKE = "connect failed"
ERROR_FIELDS = ("code", "type", "status", "status_code", "http_status", "message", "reason")
NESTED_ERROR_FIELDS = ("error", "status_details", "reason", "response")

INFO = SessionInfo(
    protocol=PROTOCOL, audio_in=AudioFormat(SAMPLE_RATE, FRAME_MS), audio_out_rate=SAMPLE_RATE,
    turn_detection="transcript", interruption="local", continuation="explicit", output_items="stream",
    output_end="exhaustion", speech_text="at_end", input_timing="stream", observation_edit="none",
    initial_observation_channel="instructions", usage_unit="connection_seconds",
    policy=TrialPolicy(
        cancel_at_end=False, connection_budget=True, connection_budget_check="tick", screenshots="hash_only",
        malformed_call_limit=3, malformed_call_reply=MALFORMED_CALL_REPLY, speak_turn_opens_on="voice_audio",
        finish_reply=FINISH_REPLY, finish_skip_reply=FINISH_SKIP_REPLY, finish_grace_s=FINISH_GRACE_S,
        finish_drain="unbounded", ask_window_speech_end="playback", late_failure_overrides_outcome=True,
        rate_limit_stops_run=True,
        barge_cut=False, gate_poll=True))


def validate_profile(profile: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` for a model profile this protocol cannot run."""
    optional = {"endpoint", "output_voice", "transcript_split_rule", "transcript_gap_s", "voice_gap_s",
                "voice_peak_min", *PROFILE_FIELDS}
    required = {"protocol", "model", "planner"}
    if set(profile) - required - optional or {"model", "planner"} - set(profile):
        raise ValueError(f"invalid {PROTOCOL} fields. Required: {sorted(required)}. Optional: {sorted(optional)}")
    for name in ("model", "planner"):
        if not isinstance(profile[name], str) or not profile[name]:
            raise ValueError(f"{name} must be a model identifier")
    if "endpoint" in profile:
        check_endpoint(profile["endpoint"])
    if profile.get("transcript_split_rule", SPLIT_RULES[0]) not in SPLIT_RULES:
        raise ValueError(f"transcript_split_rule must be one of {SPLIT_RULES}")
    for name in ("transcript_gap_s", "voice_gap_s", "voice_peak_min"):
        value = profile.get(name, 0.0)
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{name} must be a finite, non-negative number")
    if profile.get("voice_peak_min", 0.0) > 1:
        raise ValueError("voice_peak_min must be between 0 and 1")
    validate_auth(profile)


def create(profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
           playback_probe: PlaybackProbe | None = None, **options: Any) -> "DelegatingRealtimeSession":
    """The session for a model profile."""
    return DelegatingRealtimeSession(profile, frame_log=frame_log, playback_probe=playback_probe, **options)


def split_instructions(instructions: str, language: str) -> tuple[str, str]:
    """``(front model instructions, planner instructions)`` made from the benchmark's instructions.

    The benchmark's instructions are a context line followed by one line per rule: the role, listening,
    narration, stopping, the tools, finishing. The front model keeps the conversational rules and is told to
    delegate; the planner keeps the context and the operating rules and is told to report back. The front
    model is told nothing about observations.
    """
    lines = instructions.splitlines()
    if len(lines) < 6:
        return instructions, instructions
    context, listening, narration, stop, tools = lines[0], lines[2], lines[3] + "\n", lines[4], lines[5]
    if language == "en":
        front = "You are the user's voice assistant. The user speaks to you in English; answer in English.\n"
        narration = narration.replace("then go straight on", "then let the backend go straight on")
        front += listening + "\n" + narration + stop.replace(
            "stop operating at once and do not go on with this task",
            "immediately tell the backend to stop this task") + "\n"
        front += ("Delegate every browser task and every change or stop instruction to the Responses backend. "
                  "You cannot act in the browser yourself. When the backend finishes, tell the user the result "
                  "truthfully in one sentence.")
        tools = tools.replace("Only the newest page snapshot stays in the conversation.",
                              "Use only the newest page snapshot; older refs may be stale.")
        latest = listening.replace("You listen while the user talks.",
                                   "Follow the requests passed by the voice assistant.")
        planner = (f"{context}\nYou operate the web browser for the user's voice assistant.\n" + latest + "\n"
                   + stop.split("; briefly confirm")[0] + ".\n" + tools
                   + "\nWhen the whole task is done, report the result to the voice assistant, then call finish_task.")
    else:
        front = "你是用户的语音助手。用户用中文跟你说话，你用中文回答。\n"
        narration = narration.replace("说完马上接着操作", "说完让后端马上接着操作")
        front += listening + "\n" + narration + stop.replace("立刻停止操作，不再继续这件事", "立刻叫后端停止这件事") + "\n"
        front += "每个浏览器任务以及用户的修改和停止指示都交给 Responses 后端。你不能自己操作浏览器。后端完成后，用一句话如实告诉用户结果。"
        tools = tools.replace("只有最新的页面快照保留在对话里。", "只使用最新的页面快照，旧 ref 可能失效。")
        latest = listening.replace("用户一边说你一边听。", "按语音助手传来的用户请求操作。")
        planner = (f"{context}\n你替用户的语音助手操作网页浏览器。\n" + latest + "\n"
                   + "- 用户叫你停下时，立刻停止操作，不再继续这件事。\n" + tools
                   + "\n- 任务全部完成后，向语音助手报告结果，然后调用 finish_task。")
    return front, planner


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


def classify_failure(envelope: Mapping[str, Any], where: str) -> SessionError | None:
    """The provider failure an error envelope stands for, or None when it is the model's own outcome.

    Only diagnostic fields are read. Structured evidence of an account problem wins over prose that mentions a
    rate limit. An error that fits no known class is a failure of kind ``protocol``.
    """
    fields: list[tuple[str, str]] = []

    def walk(obj: Any) -> None:
        if not isinstance(obj, dict):
            return
        for k, v in obj.items():
            if k in NESTED_ERROR_FIELDS and isinstance(v, dict):
                walk(v)
            elif k in ERROR_FIELDS:
                fields.append((k, str(v)))

    walk(envelope)
    structured = [v for k, v in fields if k != "message"]
    codes = " ".join(v.lower() for v in structured)
    message = " ".join(v for k, v in fields if k == "message")
    text = re.sub(r"[_-]+", " ", codes + " " + message.lower())
    detail = f"{PROTOCOL} {where}: {json.dumps(envelope, ensure_ascii=False)}"
    if (any(v.lower() in ACCOUNT_ERROR_CODES for v in structured) or re.search(r"\b(?:401|403)\b", codes)
            or AUTH_ERROR.search(re.sub(r"[_-]+", " ", codes)) or ACCOUNT_TEXT.search(text)):
        return SessionError(detail, "quota")
    if RATE_ERROR.search(text):
        return SessionError(detail, "rate_limit", details={"rate_limit": {
            "where": where, "type": "provider", "code": codes, "message": message or codes, "retry_after_s": None}})
    if QUOTA_TEXT.search(text):
        return SessionError(detail, "quota")
    if any(classify_error({"code": v}) for v in structured) or re.search(r"\b(?:500|502|503|504)\b", codes):
        return SessionError(detail, "infra")
    if any(v.lower() in MODEL_REASONS for v in structured):
        return None
    return SessionError(detail, "protocol")


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def planner_tokens(usage: Any) -> dict[str, int] | None:
    """``{"input", "output", "cached"}`` token counts of a planner response's usage object; None when it does
    not carry both totals."""
    if not isinstance(usage, dict) or not _number(usage.get("input_tokens")) or not _number(
            usage.get("output_tokens")):
        return None
    details = usage.get("input_tokens_details")
    cached = details.get("cached_tokens") if isinstance(details, dict) else None
    return {"input": usage["input_tokens"], "output": usage["output_tokens"],
            "cached": cached if _number(cached) else 0}


class DelegatingRealtimeSession(BaseSession):
    """A front voice model with a delegated planner, on one WebSocket (module docstring)."""

    info = INFO

    def __init__(self, profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
                 playback_probe: PlaybackProbe | None = None, http_session: Callable[[], Any] | None = None):
        super().__init__(frame_log=frame_log, playback_probe=playback_probe)
        validate_profile({"protocol": PROTOCOL, **profile})
        self.profile = dict(profile)
        self.key_env = key_variable(profile, KEY_ENV)
        self.model, self.planner = profile["model"], profile["planner"]
        self.voice = profile.get("output_voice", DEFAULT_VOICE)
        self.url = profile.get("endpoint", OFFICIAL_URL)
        self.split_rule = profile.get("transcript_split_rule", SPLIT_RULES[0])
        self.transcript_gap_s = profile.get("transcript_gap_s", TRANSCRIPT_GAP_S)
        self.output_options = {"voice_peak_min": profile.get("voice_peak_min", VOICE_PEAK_MIN),
                               "voice_gap_s": profile.get("voice_gap_s", VOICE_GAP_S),
                               "transcript_lead_ms": OUTPUT_TRANSCRIPT_LEAD_MS, "response_prefix": VOICE_PREFIX}
        self.prices = PLANNER_PRICES.get(self.planner)
        self.warnings: list[str] = []
        if self.model != DEFAULT_MODEL or self.voice != DEFAULT_VOICE:
            self.warnings.append(f"the session was developed against {DEFAULT_MODEL} with the voice "
                                 f"{DEFAULT_VOICE}; {self.model} / {self.voice} is passed through unchecked")
        if self.prices is None:
            self.warnings.append(f"no price is known for the planner {self.planner}: no cost estimate")
        if self.url != OFFICIAL_URL:
            self.warnings.append("the endpoint is not the official one: the key and the trial's data are sent "
                                 "to it")
        self._http_session = http_session
        self._key: str | None = None
        self._transport: WebSocketTransport | None = None
        self._config: SessionConfig | None = None
        self._n_requests = 0
        self._side: list[AgentEvent] = []  # events produced outside the receive path
        self._side_ready = asyncio.Event()
        self._failure: SessionError | None = None  # the most severe provider failure seen in any frame
        self._raised = False
        self._connected_at: float | None = None
        self._closed_at: float | None = None
        self._started_at: float | None = None
        self._first_append_at: float | None = None
        self._output_samples = 0  # all audio of the output stream, silence included
        self._speaking = False
        self._last_fragment_at: float | None = None
        self._run_open = False
        self._n_runs = 0
        self._delegations: set[str] = set()
        self._planner: dict[str, dict[str, Any]] = {}  # planner response id -> delegation, calls, completed
        self._current: dict[str, str] = {}  # delegation id -> its newest planner response
        self._call_owner: dict[Any, tuple[str, str]] = {}  # call id -> (delegation id, planner response id)
        self._seen_calls: set[str] = set()
        self._sent: list[dict[str, Any]] = []  # tool outputs sent so far
        self._start_sha1 = ""
        self._seconds: dict[str, Any] = {}  # the newest cumulative usage of the front model
        self._planner_usage: dict[str, Any] = {}
        self._planner_ids: set[str] = set()
        self._missing_usage = self._final_usage = self._session_closed = False
        self.unknown_events: dict[str, int] = {}

    # ------------------------------------------------------------------ helpers
    def secrets(self) -> tuple[str, ...]:
        return (self._key,) if self._key else ()

    def scrub(self, value: Any) -> Any:
        """``value`` with the key replaced in every string, object keys included."""
        if isinstance(value, str):
            return value.replace(self._key, "***") if self._key else value
        if isinstance(value, dict):
            return {self.scrub(k): self.scrub(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.scrub(v) for v in value]
        return value

    def connection_seconds(self) -> float | None:
        if self._connected_at is None:
            return 0.0
        return (self._closed_at or time.monotonic()) - self._connected_at

    def _remember(self, failure: SessionError | None) -> None:
        """Keep the most severe failure: the account's, then a rate limit, then any other; the first of equals."""
        if failure is None:
            return

        def severity(exc: SessionError) -> int:
            return 2 if exc.kind == "quota" else int(exc.kind == "rate_limit")

        if failure.kind == "protocol":
            self._report(Notice(time.monotonic(), name="protocol_diagnostic", data={"error": str(failure)}))
        if self._failure is None or severity(failure) > severity(self._failure):
            self._failure = failure

    def _report(self, event: AgentEvent) -> None:
        """Queue an event that did not come from a server frame; ``events()`` yields it at once."""
        self._side.append(event)
        self._side_ready.set()

    def _take_reported(self) -> list[AgentEvent]:
        out, self._side = self._side, []
        self._side_ready.clear()
        return out

    def _diagnostic(self, message: str) -> SessionError:
        return SessionError(f"{PROTOCOL}: {message}", "protocol")

    def _request_id(self) -> str:
        self._n_requests += 1
        return REQUEST_ID.format(n=self._n_requests)

    async def _send(self, event: Mapping[str, Any]) -> None:
        try:
            await self._transport.send(event)
        except Exception as exc:
            if not _network_error(exc):
                raise
            raise SessionError(self.scrub(f"send failed: {type(exc).__name__}: {exc}"), "infra",
                               where="send") from None

    # ------------------------------------------------------------------ setup
    def session_payload(self, config: SessionConfig) -> dict[str, Any]:
        """The ``session`` object of ``session.start``."""
        instructions = config.options.get("delegation_instructions")
        if instructions is None:
            instructions = split_instructions(config.instructions, config.language)
        front, planner = (self.scrub(x) for x in instructions)
        page = self.scrub(text_of(config.initial_observation.content)) if config.initial_observation else None
        self._start_sha1 = hashlib.sha1((page or "").encode()).hexdigest()
        tools = self.scrub([dict(wire_tool(t), strict=False) for t in config.tools])  # optional arguments stay so
        return {"model": self.model,
                "audio": {"format": {"type": "audio/pcm", "rate": SAMPLE_RATE}, "output": {"voice": self.voice}},
                "delegation": {"type": "responses", "responses": {
                    "model": self.planner, "tool_choice": "auto",
                    "instructions": planner + (PAGE_SEPARATOR + page if page is not None else ""), "tools": tools}},
                "instructions": front}

    async def start(self, config: SessionConfig) -> SessionRecord:
        for message in self.warnings:
            warnings.warn(message, stacklevel=2)
        self._key = os.environ.get(self.key_env)
        if not self._key:
            raise SessionError(f"{self.key_env} is not set", "quota", where="connect")
        self._config = config
        auth = {k: self.profile[k] for k in PROFILE_FIELDS if k in self.profile}
        self._transport = WebSocketTransport(self.url, auth_headers(auth, self._key), frame_log=self.frame_log,
                                             http_session=self._http_session, refuse_redirects=True)
        try:
            await asyncio.wait_for(self._transport.connect(), SETUP_WAIT_S)
        except RedirectRefused:
            raise SessionError("the endpoint redirected the WebSocket handshake", "infra", where="connect") from None
        except (ConnectError, asyncio.TimeoutError) as exc:
            failure = classify_failure({"status": getattr(exc, "status", None),
                                        "message": self.scrub(f"{type(exc).__name__}: {exc}")}, HANDSHAKE)
            failure = failure or SessionError(self.scrub(f"{HANDSHAKE}: {exc}"), "infra")
            failure.where, failure.status = "connect", getattr(exc, "status", None)
            self._failure = failure
            raise failure from None
        self._connected_at = time.monotonic()
        try:
            return await asyncio.wait_for(self._configure(config), SETUP_WAIT_S)
        except asyncio.TimeoutError:
            await self._shut()
            raise SessionError("session setup timed out", "infra", where="setup") from None
        except SessionError:
            await self._shut()  # the session may exist on the server: close it properly
            raise

    async def _configure(self, config: SessionConfig) -> SessionRecord:
        payload = self.session_payload(config)
        await self._send({"type": "session.start", "event_id": START_EVENT_ID, "session": payload})
        while (frame := await self._read()) is not None:
            ev = frame[1]
            if self._failure:
                self._raised = True
                raise self._failure
            if ev["type"] == "session.closed":
                raise SessionError("the session closed during setup", "infra", where="setup")
            if ev["type"] == "session.started":
                resolved = ev.get("session")
                missing, different = check_echo(payload, resolved if isinstance(resolved, dict) else {})
                if different:
                    raise SessionError("session.started contradicts the requested session: " + ", ".join(different),
                                       "infra", where="setup")
                responses = payload["delegation"]["responses"]
                return SessionRecord(
                    model=self.model, voice=self.voice, endpoint=self.url,
                    session_echo=resolved if isinstance(resolved, dict) else {},
                    tools=tuple(t["name"] for t in responses["tools"]),
                    notes={"planner": self.planner, "planner_prices_per_1m": self.prices,
                           "front_price_per_min": FRONT_PRICE_PER_MIN, "config_echo_missing": missing,
                           "start_observation_channel": "delegation.responses.instructions",
                           "start_observation_sha1": self._start_sha1,
                           "front_instructions_sha1": hashlib.sha1(payload["instructions"].encode()).hexdigest(),
                           "transcript_split_rule": self.split_rule, "transcript_gap_s": self.transcript_gap_s,
                           "output": dict(self.output_options), "warnings": list(self.warnings)})
        raise SessionError(f"the WebSocket closed during setup ({self.scrub(self._transport.closed or '')})",
                           "infra", where="setup")

    # ------------------------------------------------------------------ client actions
    async def send_audio(self, frame: bytes) -> None:
        await self._send({"type": "session.input_audio.append", "audio": base64.b64encode(frame).decode()})
        if self._first_append_at is None:
            self._first_append_at = time.monotonic()
            self._report(ClockAnchor(self._first_append_at, name="first_audio_append"))

    async def tool_result(self, result: ToolResult, observation: Observation | None = None) -> ToolDelivery:
        output = self.scrub(text_of(result.content))
        request_id = self._request_id()
        await self._send({"type": "response.item.create", "event_id": request_id, "item": {
            "type": "function_call_output", "call_id": result.call_id, "output": output}})
        delegation, response = self._call_owner.get(result.call_id, (None, None))
        sent = {"event_id": request_id, "call_id": result.call_id, "delegation_id": delegation,
                "backend_response_id": response}
        self._sent.append(sent)
        self._report(Notice(time.monotonic(), name="output_sent", data={
            **sent, "output_sha1": hashlib.sha1(output.encode()).hexdigest()[:12]}))
        return "sent"

    async def request_response(self) -> None:
        await self._send({"type": "response.create", "event_id": self._request_id()})

    # ------------------------------------------------------------------ frames
    async def _read(self) -> tuple[float, dict[str, Any]] | None:
        """The next server frame with its arrival time, validated and metered; None once the socket has closed.
        A provider failure the frame reports is remembered, a frame that cannot be read raises."""
        raw = await self._transport.receive()
        if raw is None:
            return None
        stamp = time.monotonic()
        if isinstance(raw, bytes):
            raise SessionError("unexpected binary frame", "infra")
        try:
            ev = json.loads(raw)
        except ValueError:
            raise SessionError("invalid JSON frame", "infra") from None
        if not isinstance(ev, dict) or not isinstance(ev.get("type"), str):
            raise SessionError("invalid event envelope", "infra")
        malformed_audio = False
        if ev["type"] == OUTPUT_AUDIO:
            try:
                pcm = base64.b64decode(ev["delta"], validate=True)
                malformed_audio = bool(len(pcm) % 2)
            except (KeyError, ValueError, TypeError):
                pcm, malformed_audio = b"", True
            ev["pcm"] = b"" if malformed_audio else pcm
            ev["delta"] = {"_audio_bytes": len(pcm), "malformed": malformed_audio}
            ev["output_stream_start_ms"] = self._output_samples * 1000 / SAMPLE_RATE
            if not malformed_audio:
                self._output_samples += len(pcm) // 2
        ev = {k: (v if k == "pcm" else self.scrub(v)) for k, v in ev.items()}
        self.frame_log.write("receive", {k: v for k, v in ev.items() if k != "pcm"})
        if ev["type"] == "session.started":
            self._started_at = stamp
        self._validate(ev)
        if malformed_audio:
            raise SessionError("invalid PCM16 audio delta", "infra")
        if ev["type"] in (INPUT_TRANSCRIPT, OUTPUT_TRANSCRIPT):
            if (not all(_number(ev.get(k)) for k in ("start_ms", "end_ms")) or not isinstance(ev.get("delta"), str)
                    or ev["end_ms"] < ev["start_ms"]):
                raise SessionError("malformed transcript delta", "infra")
        try:
            self._meter(ev)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise SessionError("malformed usage packet", "infra") from None
        if ev["type"] == "error":
            self._remember(classify_failure(ev, "error"))
        elif ev["type"] == "response.event":
            nested = ev.get("event") or {}
            status = (nested.get("response") or {}).get("status")
            if nested.get("type") in ("response.failed", "response.incomplete", "error") or status in (
                    "failed", "incomplete"):
                self._remember(classify_failure(nested, "response.event"))
        return stamp, ev

    def _validate(self, ev: Mapping[str, Any]) -> None:
        """Remember a protocol failure for an event, status or close reason the protocol does not document."""
        nested = (ev.get("event") or {}) if ev["type"] == "response.event" else ev
        kind = nested.get("type", "")
        if kind not in (PLANNER_EVENTS if ev["type"] == "response.event" else SERVER_EVENTS):
            self.unknown_events[kind] = self.unknown_events.get(kind, 0) + 1
            self._report(Notice(time.monotonic(), name="unknown_event", data={
                "event_type": kind, "count": self.unknown_events[kind]}))
            status = (nested.get("response") or {}).get("status", nested.get("status"))
            if TERMINAL_NAME.search(kind) or status is not None:
                self._remember(self._diagnostic(f"unknown terminal event: {kind}"))
        terminal = kind in PLANNER_ENDS
        status = (nested.get("response") or {}).get("status", kind.removeprefix("response.") if terminal else None)
        allowed = ("completed", "failed", "incomplete") if terminal else (
            None, "queued", "in_progress", "completed", "failed", "incomplete")
        if status not in allowed:
            self._remember(self._diagnostic(f"unknown response status: {status}"))
        if ev["type"] == "session.closed" and ev.get("reason") not in CLOSE_REASONS:
            self._remember(self._diagnostic(f"unknown session.closed reason: {ev.get('reason')}"))

    def _meter(self, ev: Mapping[str, Any]) -> None:
        kind = ev["type"]
        if kind in ("session.usage.updated", "session.closed"):
            usage = ev.get("usage")
            if isinstance(usage, dict):
                if "seconds" in usage and not _number(usage["seconds"]):
                    raise ValueError("invalid cumulative billable seconds")
                self._seconds = usage  # cumulative snapshots, never summed
            if kind == "session.closed":
                self._session_closed = True
                self._final_usage = isinstance(usage, dict) and _number(usage.get("seconds"))
        elif kind == "session.delegation.created":
            response_id = (ev.get("delegation") or {}).get("response_id")
            if response_id:
                self._planner_ids.add(response_id)
            else:
                self._missing_usage = True
        elif kind == "response.event":
            nested = ev.get("event") or {}
            response = nested.get("response") or {}
            response_id = response.get("id")
            if nested.get("type") in ("response.created", "response.completed"):
                if not response_id:
                    self._missing_usage = True
                else:
                    self._planner_ids.add(response_id)
                    if nested["type"] == "response.completed" and planner_tokens(response.get("usage")):
                        self._planner_usage.setdefault(response_id, response["usage"])

    # ------------------------------------------------------------------ events
    async def events(self) -> AsyncIterator[AgentEvent]:
        if self._started_at is not None:
            yield ClockAnchor(self._started_at, name="session_started")
        reading: asyncio.Future | None = None
        reported: asyncio.Future | None = None
        try:
            while True:
                if reading is None:
                    reading = asyncio.ensure_future(self._read())
                if reported is None:
                    reported = asyncio.ensure_future(self._side_ready.wait())
                timeout = None
                if self._speaking:
                    timeout = max(0.0, self._last_fragment_at + self.transcript_gap_s - time.monotonic())
                done, _ = await asyncio.wait({reading, reported}, timeout=timeout,
                                             return_when=asyncio.FIRST_COMPLETED)
                if not done:  # no fragment for the gap time: the user's turn is over
                    self._speaking = False
                    yield SpeechStopped(time.monotonic())
                    continue
                if reported in done:
                    reported = None
                for out in self._take_reported():
                    yield out
                if reading not in done:
                    continue
                try:
                    frame = reading.result()
                finally:
                    reading = None
                    for out in self._take_reported():  # what reading the frame itself reported
                        yield out
                if frame is None:
                    break
                for out in self._decode(*frame):
                    yield out
        finally:
            for pending in (reading, reported):
                if pending is not None:
                    pending.cancel()
        yield SessionClosed(time.monotonic(), reason=self.scrub(self._transport.closed or ""), by="server")

    def _decode(self, stamp: float, ev: Mapping[str, Any]) -> list[AgentEvent]:
        out: list[AgentEvent] = []
        if self._failure is not None:
            self._raised = True
            raise self._failure
        kind = ev["type"]
        if kind == INPUT_TRANSCRIPT:
            gap = self._last_fragment_at is not None and stamp - self._last_fragment_at > self.transcript_gap_s
            if not self._run_open or gap:
                self._n_runs += 1
                self._run_open = True
            self._last_fragment_at = stamp
            if not self._speaking:
                self._speaking = True
                out.append(SpeechStarted(stamp))
            out.append(InputTranscript(stamp, item_id=INPUT_RUN_ID.format(n=self._n_runs), text=ev["delta"],
                                       final=False, start_ms=ev["start_ms"], end_ms=ev["end_ms"],
                                       extra={"anchor": INPUT_CLOCK_ANCHOR, "blank_counts": True}))
            return out
        if self.split_rule == "consecutive":
            self._run_open = False
            if self._speaking:
                self._speaking = False
                out.append(SpeechStopped(stamp))
        if kind == "session.delegation.created":
            out += self._delegation_created(stamp, ev)
        elif kind == "response.event":
            if (ev.get("event") or {}).get("type") in PLANNER_EVENTS:
                out += self._planner_event(stamp, ev)
        elif kind == OUTPUT_TRANSCRIPT:
            out.append(OutputTranscript(stamp, text=ev["delta"], final=False, start_ms=ev["start_ms"],
                                        end_ms=ev["end_ms"]))
        elif kind == OUTPUT_AUDIO:
            out.append(AudioOut(stamp, pcm=ev["pcm"], sample_rate=SAMPLE_RATE, stream_ms=ev["output_stream_start_ms"]))
        elif kind == "session.usage.updated":
            out.append(UsageUpdate(stamp, usage=Usage(raw=ev.get("usage"))))
        elif kind == "session.closed":
            if ev.get("reason") != "content":
                raise SessionError(f"the session closed before the trial ended: {ev.get('reason')}", "infra")
            out.append(ProviderError(stamp, data={"error_type": "session.closed", "code": "content", "param": None,
                                                  "event_id": ev.get("event_id"), "message": "session closed"},
                                     error=ModelError("content", "the session was closed for its content", "content")))
        return out

    def _delegation_created(self, stamp: float, ev: Mapping[str, Any]) -> list[AgentEvent]:
        delegation = (ev.get("delegation") or {}).get("id")
        if not isinstance(delegation, str) or not delegation:
            raise SessionError("delegation.created without an id", "infra")
        if delegation in self._delegations:
            raise SessionError("a delegation id was used twice", "infra")
        self._delegations.add(delegation)
        return [ResponseAnnounced(stamp, announcement_id=delegation),
                Notice(stamp, name="delegation_context", data={
                    "delegation_id": delegation, "offset_ms": ev.get("offset_ms"),
                    "initial_snapshot_sha1": self._start_sha1, "sent_before": copy.deepcopy(self._sent)})]

    def _planner_event(self, stamp: float, ev: Mapping[str, Any]) -> list[AgentEvent]:
        delegation, event = ev.get("delegation_id"), ev.get("event") or {}
        if delegation not in self._delegations:
            raise SessionError("a planner event names an unknown delegation", "infra")
        kind, response = event.get("type"), event.get("response") or {}
        if kind == "response.created":
            response_id = response.get("id")
            if not isinstance(response_id, str) or not response_id or response_id in self._planner:
                raise SessionError("a planner response has no id, or one used before", "infra")
            prior = self._current.get(delegation)
            if prior is not None and not self._planner[prior]["completed"]:
                raise SessionError("overlapping planner responses in one delegation", "infra")
            self._planner[response_id] = {"delegation": delegation, "calls": [], "completed": False}
            self._current[delegation] = response_id
            return [ResponseStarted(stamp, response_id=response_id, announcement_id=delegation),
                    Notice(stamp, name="backend_response_created", data={"delegation_id": delegation,
                                                                         "response_id": response_id})]
        if kind == "response.output_item.done":
            item = event.get("item") or {}
            if item.get("type") != "function_call":
                return []
            response_id = self._current.get(delegation)
            state = self._planner.get(response_id)
            if state is None or state["completed"] or state["delegation"] != delegation:
                raise SessionError("a tool call arrived without an open planner response", "infra")
            call = ToolCall(call_id=item.get("call_id"), name=item.get("name"), arguments=item.get("arguments"),
                            response_id=response_id, batch_id=response_id)
            state["calls"].append(call)
            return [ToolCallEvent(stamp, call=call, dispatch=False)]
        if kind in PLANNER_ENDS:
            response_id = response.get("id")
            state = self._planner.get(response_id)
            if state is None or state["delegation"] != delegation:
                raise SessionError("a planner response ended that never started", "infra")
            if state["completed"]:
                return []
            state["completed"] = True
            status = response.get("status", kind.removeprefix("response."))
            tokens = planner_tokens(response.get("usage"))
            out: list[AgentEvent] = []
            if status == "completed":  # the calls of a response that failed or stayed incomplete are never run
                out += [ToolCallEvent(stamp, call=self._checked(call)) for call in state["calls"]]
            out.append(ResponseDone(
                stamp, response_id=response_id, status=status,
                usage=Usage(tokens=tokens or {}, complete=tokens is not None, raw=response.get("usage")),
                error=ModelError("failed_response", "") if status == "failed" else None))
            return out
        return []

    def _checked(self, call: ToolCall) -> ToolCall:
        """The call as it is issued for execution: marked malformed when its id, name or arguments are unusable
        (a missing or repeated id cannot be answered), else with its arguments re-serialised without the key."""
        try:
            arguments = json.loads(call.arguments)
        except (ValueError, TypeError):
            arguments = None
        usable_id = isinstance(call.call_id, str) and bool(call.call_id) and call.call_id not in self._seen_calls
        if isinstance(call.call_id, str) and call.call_id:
            self._seen_calls.add(call.call_id)
            self._call_owner[call.call_id] = (self._planner[call.response_id]["delegation"], call.response_id)
        if not usable_id or not isinstance(call.name, str) or not call.name or not isinstance(arguments, dict):
            return ToolCall(call.call_id, call.name, call.arguments, call.response_id, batch_id=call.batch_id,
                            malformed=MALFORMED_CALL, answerable=usable_id)
        return ToolCall(call.call_id, call.name, json.dumps(self.scrub(arguments), ensure_ascii=False),
                        call.response_id, batch_id=call.batch_id)

    # ------------------------------------------------------------------ usage and close
    def usage(self) -> Usage:
        """The session's usage: billable seconds of the front model, tokens of the planner's responses and,
        when the planner's prices are known, a cost estimate."""
        totals = {"input_tokens": 0, "cached_tokens": 0, "output_tokens": 0}
        for raw in self._planner_usage.values():
            tokens = planner_tokens(raw)
            totals["input_tokens"] += tokens["input"]
            totals["output_tokens"] += tokens["output"]
            totals["cached_tokens"] += tokens["cached"]
        seconds = self._seconds.get("seconds", 0)
        cost = None
        if self.prices is not None:
            cost = seconds * FRONT_PRICE_PER_MIN / 60 + (
                (totals["input_tokens"] - totals["cached_tokens"]) * self.prices["input"]
                + totals["cached_tokens"] * self.prices["cached"]
                + totals["output_tokens"] * self.prices["output"]) / 1e6
            cost = round(cost, 8)
        complete = bool(self._final_usage and not self._missing_usage
                        and self._planner_ids <= self._planner_usage.keys())
        return Usage(tokens=totals, seconds={"billable": seconds, "connection": self.connection_seconds()},
                     cost=cost, currency="USD" if cost is not None else None, complete=complete,
                     raw={"planner": self.planner, "front": dict(self._seconds),
                          "planner_responses": dict(self._planner_usage), "session_closed": self._session_closed})

    async def close(self) -> Usage:
        """Ask the service to close the session, read until it confirms (the final usage arrives with the
        confirmation), close the socket and return the usage. Raises a provider failure that was found in a
        frame and has not ended the trial yet; the usage is in its ``details``."""
        await self._shut()
        usage = self.usage()
        if self._failure is not None and not self._raised:
            self._raised = True
            raise SessionError(str(self._failure), self._failure.kind, where="close",
                               details={**self._failure.details, "usage": usage})
        return usage

    async def _shut(self) -> None:
        """The close handshake and the end of the connection, once."""
        if self._transport is None or self._connected_at is None or self._closed_at is not None:
            return
        try:
            if not self._session_closed and self._transport.closed is None:
                await asyncio.wait_for(self._send({"type": "session.close"}), CLOSE_WAIT_S)
                await asyncio.wait_for(self._drain(), CLOSE_WAIT_S)
        except (SessionError, asyncio.TimeoutError):
            pass  # the outcome is decided: only the final usage is lost
        finally:
            try:
                await asyncio.wait_for(self._transport.close(), CLOSE_WAIT_S)
            except (asyncio.TimeoutError, OSError):
                pass
            self._closed_at = time.monotonic()

    async def _drain(self) -> None:
        while not self._session_closed and await self._read() is not None:
            pass


def _network_error(exc: BaseException) -> bool:
    import aiohttp

    return isinstance(exc, (aiohttp.ClientError, ConnectionError, TimeoutError))
