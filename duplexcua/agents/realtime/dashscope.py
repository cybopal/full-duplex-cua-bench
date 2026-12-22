"""The DashScope WebSocket connection shared by the two Qwen sessions.

What both protocols have in common: the endpoint and its credential, redaction of the workspace's private
strings, classification of provider failures, validation of the event envelope, and the 16 kHz microphone
format. The protocol modules add their own events on top.

Private strings. A DashScope endpoint is addressed by a workspace host name, which identifies the account. The
key, the host, its first label and the workspace id are replaced in everything the session sends to the model,
logs or reports (:class:`Redaction`).

Failures. A provider error is the account's (``quota``), a rate limit (``rate_limit``) or another provider
failure (``infra``): the trial has no result. A content decision of the provider's moderation is the model's
outcome and is scored (:func:`provider_failure` returns None for it).
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
import warnings
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote, urlsplit

from ...api import FrameLog, PlaybackProbe, SessionError
from ..auth import auth_headers, key_variable
from ..base import BaseSession
from ..transport import ConnectError, RedirectRefused, WebSocketTransport

KEY_ENV = "DASHSCOPE_API_KEY"
WORKSPACE_ENV = "DASHSCOPE_WORKSPACE_ID"
INPUT_RATE = 16000  # PCM16 mono in
FRAME_MS = 20
MIN_GAP_MS = 18  # the service drops frames that arrive closer together
OUTPUT_RATE = 24000  # PCM16 mono out
SETUP_WAIT_S = 30.0
CLOSE_WAIT_S = 3.0
OFFICIAL_HOST_SUFFIX = "aliyuncs.com"
HOST_TOKEN, KEY_TOKEN = "<WS>", "***"
ACCOUNT_ERROR = re.compile(r"Invalid[ _-]?Api[ _-]?Key|Unauthorized|AccessDenied|Arrearage|InsufficientBalance|"
                           r"overdue|欠费|余额|\b(?:401|402|403)\b", re.I)
RATE_ERROR = re.compile(r"throttl|ratequota|rate[ _-]?limit|too many requests|\b429\b", re.I)
CONTENT_ERROR = re.compile(r"DataInspectionFailed|content_filter|moderation", re.I)
ACCOUNT_STATUSES = frozenset({"401", "402", "403"})
RATE_STATUS = "429"
NESTED_ERROR_FIELDS = ("event", "response", "status_details", "error")
PAGE_CHANNELS = ("user_item", "instructions")


class Redaction:
    """Replaces the workspace's private strings: the key by ``***``; the host, its first label and the
    workspace id by ``<WS>``. Host names are matched without regard to case."""

    def __init__(self, key: str, host: str, workspace: str | None = None):
        self.key, self.host = key, host
        label = host.partition(".")[0]
        self._replacements = {value: token for value, token in (
            (host, HOST_TOKEN), (label, HOST_TOKEN), (workspace, HOST_TOKEN), (key, KEY_TOKEN)) if value}
        hosts = {host, label}
        patterns = [f"(?i:{re.escape(s)})" if s in hosts else re.escape(s)
                    for s in sorted(self._replacements, key=len, reverse=True)]
        self._pattern = re.compile("|".join(patterns)) if patterns else None

    def secrets(self) -> tuple[str, ...]:
        return tuple(self._replacements)

    def scrub(self, value: Any) -> Any:
        """``value`` with every private string replaced, in strings, lists and mappings (keys included)."""
        if isinstance(value, Mapping):
            return {self.scrub(k): self.scrub(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.scrub(v) for v in value]
        if isinstance(value, str) and self._pattern:
            return self._pattern.sub(lambda m: self._replacements.get(m[0], HOST_TOKEN), value)
        return value

    def scrub_arguments(self, arguments: Any) -> Any:
        """Tool-call arguments (JSON text) with private strings replaced. The text is parsed first, so that a
        JSON escape cannot hide one; arguments without any come back unchanged."""
        try:
            parsed = json.loads(arguments)
        except (ValueError, TypeError):
            return self.scrub(arguments)
        clean = self.scrub(parsed)
        return arguments if clean == parsed else json.dumps(clean, ensure_ascii=False)


def official_host(host: str) -> bool:
    """Whether ``host`` is a DashScope workspace host name."""
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    return len(host) <= 253 and re.fullmatch(rf"(?:{label}\.)+{re.escape(OFFICIAL_HOST_SUFFIX)}", host,
                                             re.I | re.ASCII) is not None


def require_string(obj: Mapping[str, Any], key: str) -> None:
    if not isinstance(obj.get(key), str) or not obj[key].strip():
        raise ValueError("invalid " + key)


def require_object(obj: Mapping[str, Any], key: str) -> dict[str, Any]:
    if not isinstance(obj.get(key), dict):
        raise ValueError("invalid " + key)
    return obj[key]


def validate_error(err: Mapping[str, Any]) -> None:
    """An error object must name what happened: a code, a message or a type."""
    for key in ("code", "message", "type"):
        value = err.get(key)
        if value is not None and not isinstance(value, str) and not (key == "code" and type(value) is int):
            raise ValueError("invalid error " + key)
    if type(err.get("code")) is int:
        return
    if not any(isinstance(err.get(k), str) and err[k].strip() for k in ("code", "message", "type")):
        raise ValueError("missing error details")


def error_objects(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """``payload`` and the objects nested in it under the fields that carry error details."""
    fields = [payload]
    for obj in fields:
        fields.extend(obj[k] for k in NESTED_ERROR_FIELDS if isinstance(obj.get(k), dict))
    return fields


def provider_failure(payload: Mapping[str, Any], where: str) -> SessionError | None:
    """The failure an error payload stands for, or None when it is a content decision (the model's outcome).

    Codes are read before messages, and a moderation code wins over a message that happens to mention an
    account or a rate limit.
    """
    text = json.dumps(payload, ensure_ascii=False)
    fields = error_objects(payload)
    codes = " ".join(str(obj[k]) for obj in fields for k in ("code", "type", "reason")
                     if isinstance(obj.get(k), (str, int)))
    if CONTENT_ERROR.search(codes):
        return None
    statuses = {str(obj.get("status")) for obj in fields}
    messages = " ".join(obj["message"] for obj in fields if isinstance(obj.get("message"), str))
    if statuses & ACCOUNT_STATUSES:
        return SessionError(f"{where}: {text}", "quota")
    rate: Any = RATE_STATUS in statuses
    for source in (codes, messages):
        if rate:
            break
        if ACCOUNT_ERROR.search(source):
            return SessionError(f"{where}: {text}", "quota")
        rate = RATE_ERROR.search(source)
        if not rate and CONTENT_ERROR.search(source):
            return None
    if rate:
        err = next((obj for obj in reversed(fields) if any(k in obj for k in ("status", "code", "message"))), payload)
        return SessionError(f"{where}: {text}", "rate_limit", details={"rate_limit": {
            "where": where, "code": err.get("code", err.get("status")), "message": err.get("message", text),
            "retry_after_s": None}})
    return SessionError(f"{where}: {text}", "infra")


class SetupContentDecision(Exception):
    """The provider's moderation ended the session during setup; ``event`` is its frame."""

    def __init__(self, event: Mapping[str, Any]):
        super().__init__("content decision during setup")
        self.event = event


def validate_profile(profile: Mapping[str, Any], protocol: str, optional: Sequence[str] = ()) -> None:
    """Raise ``ValueError`` for a model profile a Qwen session cannot run. A host outside DashScope is allowed
    (a compatible server) and only warned about when the session starts."""
    from ..auth import PROFILE_FIELDS, validate_auth

    allowed = {"protocol", "model", "host", "endpoint", "output_voice", "page", *PROFILE_FIELDS, *optional}
    if set(profile) - allowed or "model" not in profile or ("host" in profile) == ("endpoint" in profile):
        raise ValueError(f"invalid {protocol} fields. Required: ['model', 'protocol'] and one of 'host' (a "
                         f"DashScope workspace host name) or 'endpoint' (the wss URL of a compatible server). "
                         f"Optional: {sorted(allowed - {'protocol', 'model', 'host', 'endpoint'})}")
    if "endpoint" in profile:
        parsed = urlsplit(profile["endpoint"])
        if (parsed.scheme not in ("ws", "wss") or not parsed.hostname or parsed.username is not None
                or re.search(r"[\s\\?#{}\x00-\x1f\x7f]", profile["endpoint"])):
            raise ValueError("endpoint must be a credential-free WS(S) URL without query or fragment")
    elif not re.fullmatch(r"[A-Za-z0-9.-]+", profile["host"]):
        raise ValueError("host must be a bare host name")
    if profile.get("page", PAGE_CHANNELS[0]) not in PAGE_CHANNELS:
        raise ValueError(f"page must be one of {PAGE_CHANNELS}")
    validate_auth(profile)


class DashScopeSession(BaseSession):
    """Connection, redaction and frame handling of a Qwen session. Subclasses set ``label`` (for messages),
    ``path`` (URL path and query, with ``{model}``), ``audio_deltas`` (the event types that carry output
    audio) and ``server_events`` (the event types the protocol documents)."""

    label = "Qwen"
    path = ""
    audio_deltas: tuple[str, ...] = ()
    server_events: frozenset[str] = frozenset()

    def __init__(self, profile: Mapping[str, Any], *, frame_log: FrameLog | None = None,
                 playback_probe: PlaybackProbe | None = None, http_session: Callable[[], Any] | None = None):
        super().__init__(frame_log=frame_log, playback_probe=playback_probe)
        self.profile = dict(profile)
        self.key_env = key_variable(profile, KEY_ENV)
        self.model = profile["model"]
        if "endpoint" in profile:
            self._endpoint = profile["endpoint"] + "?" + self.path.partition("?")[2]
        else:
            self._endpoint = f"wss://{profile['host']}{self.path}"
        self._host = profile.get("host", "")  # a workspace host name is private; a compatible server's is not
        self._http_session = http_session
        self._redaction = Redaction("", self._host)
        self._transport: WebSocketTransport | None = None
        self._send_lock = asyncio.Lock()
        self._preclock: list[tuple[float, dict[str, Any]]] = []  # frames that arrived during setup
        self._connected_at: float | None = None
        self._late_failure: SessionError | None = None
        self.protocol_errors = 0
        self.unknown_events: dict[str, int] = {}
        self.warnings: list[str] = []

    # ------------------------------------------------------------------ private strings
    def secrets(self) -> tuple[str, ...]:
        return self._redaction.secrets()

    def scrub(self, value: Any) -> Any:
        return self._redaction.scrub(value)

    def public_url(self) -> str:
        """The endpoint without the workspace's host name."""
        return self.scrub(self._endpoint).format(model=quote(self.scrub(self.model), safe="<>*"))

    # ------------------------------------------------------------------ failures
    def _remember(self, failure: SessionError) -> None:
        """Keep the most severe failure seen: an account failure, then a rate limit, then any other."""
        def severity(exc: SessionError) -> int:
            return 2 if exc.kind == "quota" else int(exc.kind == "rate_limit")

        if self._late_failure is None or severity(failure) > severity(self._late_failure):
            self._late_failure = failure

    def _diagnostic(self, message: str) -> SessionError:
        """A frame the protocol does not allow: a provider failure of kind ``protocol``."""
        self.protocol_errors += 1
        failure = SessionError(f"{self.label}: {message}", "protocol")
        self._remember(failure)
        return failure

    def _failure(self, event: Mapping[str, Any]) -> SessionError | None:
        """The provider failure ``event`` reports, remembered; None for a content decision."""
        failure = provider_failure(event, f"{self.label} {event['type']}")
        if failure is not None:
            self._remember(failure)
        return failure

    # ------------------------------------------------------------------ connection
    async def _connect(self) -> None:
        key = os.environ.get(self.key_env, "")
        if not key:
            raise SessionError(f"{self.key_env} is not set", "quota", where="connect")
        self._redaction = Redaction(key, self._host, os.environ.get(WORKSPACE_ENV))
        if self._host and not official_host(self._host):
            message = f"{self.label}: the host is not a DashScope workspace host name (*.{OFFICIAL_HOST_SUFFIX})"
            self.warnings.append(message)
            warnings.warn(message, stacklevel=2)
        url = self._endpoint.format(model=quote(self.model, safe=""))
        self._transport = WebSocketTransport(url, auth_headers(self.profile, key), frame_log=self.frame_log,
                                             http_session=self._http_session, refuse_redirects=True)
        where = self.label + " connect failed"
        try:
            await asyncio.wait_for(self._transport.connect(), SETUP_WAIT_S)
        except RedirectRefused:
            raise SessionError(f"{self.label} refused a WebSocket redirect", "infra", where="connect") from None
        except (ConnectError, asyncio.TimeoutError) as exc:
            detail = self.scrub({"status": getattr(exc, "status", None), "message": str(exc)})
            failure = provider_failure(detail, where) or SessionError(where, "infra")
            failure.where = "connect"
            raise failure from None
        self._connected_at = time.monotonic()

    def connection_seconds(self) -> float:
        """Seconds since the connection was opened."""
        return 0.0 if self._connected_at is None else time.monotonic() - self._connected_at

    async def _send(self, event: Mapping[str, Any]) -> None:
        async with self._send_lock:
            await self._send_locked(event)

    async def _send_locked(self, event: Mapping[str, Any]) -> None:
        if self._transport.closed is not None:
            raise SessionError(f"{self.label} send on closed WebSocket", "infra", where="send")
        try:
            await self._transport.send(event)
        except Exception as exc:
            if not _network_error(exc):
                raise
            raise SessionError(self.scrub(f"{type(exc).__name__}: {exc}"), "infra", where="send") from None

    async def _receive(self) -> dict[str, Any] | None:
        """The next server event, validated and scrubbed; None once the socket has closed. Output audio is
        decoded to ``event["pcm"]`` and never passes through the scrubber."""
        raw = await self._transport.receive()
        if raw is None:
            return None
        if isinstance(raw, bytes):
            self.frame_log.write("receive", {"binary_bytes": len(raw)})
            raise self._diagnostic("unexpected binary WebSocket frame")
        try:
            event = json.loads(raw)
        except ValueError:
            event = None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str) or not event["type"].strip():
            self.frame_log.write("receive", {"malformed_json_chars": len(raw)})
            raise self._diagnostic("invalid JSON event envelope")
        carries_audio = event["type"] in self.audio_deltas
        audio = event.pop("delta", None) if carries_audio else None
        event = self._scrub_event(event)
        self.frame_log.write("receive", {**event, "delta": audio} if carries_audio else event)
        if carries_audio:
            try:
                event["pcm"] = base64.b64decode(audio, validate=True)
                if len(event["pcm"]) % 2:
                    raise ValueError
            except (ValueError, TypeError):
                raise self._diagnostic("invalid PCM16 delta") from None
        kind = event["type"]
        if kind not in self.server_events:
            self.unknown_events[kind] = self.unknown_events.get(kind, 0) + 1
        try:
            self._validate(event)
            if kind == "error" and not self._is_benign_error(event):
                self.protocol_errors += 1
            self._meter(event)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            raise self._diagnostic("malformed " + kind + " event") from None
        return event

    def _scrub_event(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {self.scrub(k): (self._redaction.scrub_arguments(v) if k == "arguments" and isinstance(v, str)
                                    else self._scrub_event(v)) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._scrub_event(v) for v in value]
        return self.scrub(value)

    def _validate(self, event: dict[str, Any]) -> None:
        """Raise for an event whose fields are unusable (subclasses extend)."""
        if event["type"] == "error":
            validate_error(require_object(event, "error"))
        elif event["type"] in ("session.created", "session.updated"):
            require_object(event, "session")

    def _meter(self, event: dict[str, Any]) -> None:
        """Bookkeeping done for every frame when it arrives, before it is handled (subclasses extend)."""

    def _is_error(self, event: Mapping[str, Any]) -> bool:
        return event["type"] == "error"

    def _is_benign_error(self, event: Mapping[str, Any]) -> bool:
        return False

    async def _expect(self, kinds: Sequence[str]) -> dict[str, Any]:
        """The next server event of one of ``kinds`` during setup. Other events are kept for ``events()``. An
        error raises: a provider failure as :class:`SessionError`, a content decision as
        :class:`SetupContentDecision`."""
        while (event := await self._receive()) is not None:
            if self._is_error(event):
                if self._is_benign_error(event):
                    self.protocol_errors += 1  # a cancelled request is not expected during setup
                failure = self._failure(event)
                if failure is not None:
                    failure.where = "setup"
                    raise failure
                raise SetupContentDecision(event)
            if event["type"] == "session.closed":
                if event.get("reason") == "content":
                    raise SetupContentDecision(event)
                raise SessionError(self.label + " closed during setup", "infra", where="setup")
            if event["type"] in kinds:
                return event
            self._preclock.append((time.monotonic(), event))
        raise SessionError(self.label + " WebSocket closed during setup", "infra", where="setup")

    async def _shutdown(self) -> str | None:
        """End the session on the wire and close the socket; returns the error text when that did not go
        cleanly (subclasses add their protocol's closing exchange)."""
        return await self._close_socket()

    async def _abandon(self) -> None:
        """Setup failed after the connection was made: end the session as far as that still works."""
        try:
            await self._shutdown()
        except Exception:  # the setup failure is the one that is reported
            pass

    async def _close_socket(self) -> str | None:
        """Close the socket within ``CLOSE_WAIT_S``; returns the error text when that fails."""
        if self._transport is None:
            return None
        try:
            await asyncio.wait_for(self._transport.close(), CLOSE_WAIT_S)
        except Exception as exc:
            return self.scrub(f"{type(exc).__name__}: {exc}")
        return None


def _network_error(exc: BaseException) -> bool:
    import aiohttp

    return isinstance(exc, (aiohttp.ClientError, ConnectionError, TimeoutError))
