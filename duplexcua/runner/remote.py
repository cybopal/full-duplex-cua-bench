"""Forward a voice link across a loopback connection. Each connection owns exactly one trial.

The engine owns clips, playback, pacing and the protocol session. Only typed events, clip references
and control messages cross the socket. Callbacks run in order on the host's receive task.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import gzip
import hmac
import io
import json
import math
import multiprocessing
from pathlib import Path
import secrets
import time
import traceback
from dataclasses import asdict, fields, replace
from typing import Any, Callable

from duplexcua.agents.transport import recording_refusals
from duplexcua.api import (CLOCK_ENGINE, AudioFormat, ContentBlock, ModelError, Observation, ObservationPolicy,
                           SessionConfig, SessionError, SessionInfo, SessionRecord, ToolCall, ToolResult, ToolSpec,
                           TrialPolicy, Usage, SpeechSpan, ToolDelivery)
from duplexcua.audio.clips import UserClip

from . import events
from .events import Activity, LinkEvent, LinkFailed
from .link import At, Receipt, VoiceLink
from .tracelog import Clock

MAX_FRAME_BYTES = 20_000_000
REQUEST_TIMEOUT = 15.0
METHOD_TIMEOUTS = {"start": 60.0, "tool_result": 45.0, "close": 30.0}
SYNC_INTERVAL = 30.0
MAX_OFFSET_AGE = 90.0
LOOPBACK = ("127.0.0.1", "::1", "localhost")
_EVENTS = {name: cls for name, cls in vars(events).items()
           if isinstance(cls, type) and issubclass(cls, LinkEvent) and cls is not LinkEvent}


def _error(exc: BaseException) -> dict[str, Any]:
    """Export the classification, frame locations and, for a failure the session classified itself, its message
    (sessions scrub their key from it; the runner scrubs the record again). Never send source lines or the text
    of any other exception."""
    if isinstance(exc, SessionError):
        failed = exc
    else:
        failed = SessionError("voice link failed", "infra" if isinstance(exc, (ConnectionError, TimeoutError))
                              else "client")
    result = {key: getattr(failed, key) for key in ("where", "kind", "status", "retry_after_s")}
    if failed is exc:
        result["message"] = str(exc)
    if failed.kind == "client":
        frames = traceback.extract_tb((exc.__cause__ or exc).__traceback__)[-10:]
        result["details"] = {"engine_frames": [f"{Path(f.filename).name}:{f.lineno} in {f.name}" for f in frames]}
    return result


def _event_data(event):
    data = {}
    for field in fields(event):
        value = getattr(event, field.name)
        if isinstance(value, BaseException):
            value = _error(value)
        elif isinstance(value, (Usage, ModelError, ToolCall)):
            value = asdict(value)
        data[field.name] = value
    return data


def _event(name, data):
    cls = _EVENTS[name]
    if cls is events.ToolCallIssued:
        data["call"] = ToolCall(**data["call"])
    if cls is events.ResponseEnded:
        if data["usage"] is not None:
            data["usage"] = Usage(**data["usage"])
        if data["failure"] is not None:
            data["failure"] = SessionError("engine failure", **data["failure"])
    if cls is LinkFailed:
        data["error"] = SessionError("engine failure", **data["error"])
    elif cls in (events.ResponseEnded, events.ProviderErrorSeen) and data["error"] is not None:
        data["error"] = ModelError(**data["error"])
    for key in ("speech", "completed", "utt_ids"):
        if key in data:
            data[key] = tuple(data[key])
    return cls(**data)


def _content(cls, value):
    if value is None:
        return None
    return cls(**{**value, "content": tuple(ContentBlock(**b) for b in value["content"])})


def _config(data):
    return SessionConfig(**{**data, "tools": tuple(ToolSpec(**t) for t in data["tools"]),
                            "observations": ObservationPolicy(**data["observations"]),
                            "initial_observation": _content(Observation, data["initial_observation"])})


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


class _Wire:
    def __init__(self, reader, writer, side):
        self.reader, self.writer, self.side = reader, writer, side
        self.sent = self.received = 0

    def send(self, kind, **data):
        payload = {"type": kind, **data}
        raw = _dump(payload)
        if len(raw) > MAX_FRAME_BYTES:
            raise ValueError("oversized voice message")
        encoding = "json"
        if len(raw) > 4096:
            payload = base64.b64encode(gzip.compress(raw)).decode("ascii")
            encoding = "gzip+base64"
        frame = _dump({"seq": self.sent + 1, self.side + "_monotonic_s": time.monotonic(),
                       "encoding": encoding, "payload": payload})
        if len(frame) > MAX_FRAME_BYTES:
            raise ValueError("oversized voice frame")
        self.writer.write(frame + b"\n")
        self.sent += 1

    async def read(self):
        raw = await self.reader.readline()
        if not raw:
            raise EOFError
        if len(raw) > MAX_FRAME_BYTES + 1:
            raise ValueError("oversized voice frame")
        frame = json.loads(raw)
        if type(frame["seq"]) is not int or frame["seq"] <= self.received:
            raise ValueError("out-of-order voice frame")
        self.received = frame["seq"]
        stamp = frame["engine_monotonic_s" if self.side == "host" else "host_monotonic_s"]
        if not math.isfinite(stamp):
            raise ValueError("invalid clock reading")
        payload = frame["payload"]
        if frame["encoding"] == "gzip+base64":
            with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(payload, validate=True))) as stream:
                raw = stream.read(MAX_FRAME_BYTES + 1)
            if len(raw) > MAX_FRAME_BYTES:
                raise ValueError("oversized voice message")
            payload = json.loads(raw)
        elif frame["encoding"] != "json":
            raise ValueError("unknown voice encoding")
        return payload, stamp


class VoiceLinkServer:
    """Supply a link factory and manifest-backed clip resolver on the engine side."""

    def __init__(self, factory: Callable[[Clock], VoiceLink], resolve: Callable[[str], UserClip], *, token: str):
        if not token:
            raise ValueError("a connection token is required")
        self.factory, self.resolve, self.token = factory, resolve, token

    async def listen(self, port=0):
        return await asyncio.start_server(self.handle, "127.0.0.1", port, limit=MAX_FRAME_BYTES + 1)

    async def handle(self, reader, writer):
        wire = _Wire(reader, writer, "engine")
        clock = Clock()
        link = previous = None
        opened = closing = False

        deliveries: set[asyncio.Task] = set()
        responses: set[str | None] = {None}

        checks = {}

        async def before_start(ident):
            future = checks[ident] = asyncio.get_running_loop().create_future()
            try:
                wire.send("check_start", utt_id=ident)
                return await asyncio.wait_for(future, REQUEST_TIMEOUT)
            finally:
                checks.pop(ident, None)

        def snapshot() -> None:
            nonlocal previous
            state = link.activity()
            pending = link.uncommitted_input()
            owed = [rid for rid in responses if link.speech_owed(rid)]
            spans = link.speech_spans()
            current = state, pending, owed, spans, link.seq, link.n_responses
            if current != previous:
                wire.send("activity", state=asdict(state), pending=pending, owed=owed,
                          spans=[asdict(s) for s in spans], seq=link.seq, n_responses=link.n_responses)
                previous = current

        async def deliver(request: dict[str, Any]) -> None:
            try:
                result = await link.tool_result(_content(ToolResult, request["result"]),
                                                _content(Observation, request["observation"]),
                                                respond=request["respond"])
                snapshot()
                wire.send("ack", id=request["id"], result=result)
                await writer.drain()
            except Exception as exc:
                with contextlib.suppress(ConnectionError):
                    wire.send("error", failure=_error(exc))
                    await writer.drain()

        async def stop_deliveries() -> None:
            active = tuple(deliveries)
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)

        def emit(ev: LinkEvent) -> None:
            if isinstance(ev, (events.ResponseBegan, events.ResponseEnded)):
                responses.add(ev.response_id)
            snapshot()
            wire.send("event", name=type(ev).__name__, data=_event_data(ev),
                      event_engine_monotonic_s=clock.t0 + ev.t)

        def tick(now):
            snapshot()
            wire.send("tick", now=clock.t0 + now, connected=link.connection_seconds())

        try:
            hello, _ = await asyncio.wait_for(wire.read(), REQUEST_TIMEOUT)
            if hello["type"] != "hello" or not hmac.compare_digest(hello["token"], self.token):
                return
            while True:
                msg, _ = await wire.read()
                method = msg["type"]
                result = None
                if method == "ping":
                    pass
                elif method == "start" and link is None:
                    link = self.factory(clock)
                    record = await link.start(_config(msg["config"]))
                    result = {"info": asdict(link.info), "record": asdict(record), "connected": link.connection_seconds()}
                elif link is None:
                    raise ValueError("voice link not started")
                elif method == "open" and not opened:
                    clock.t0 = msg["origin"]
                    opened = True
                    link.open(emit, tick)
                elif method == "close":
                    closing = True
                    await stop_deliveries()
                    result = {"usage": asdict(await link.close()), "connected": link.connection_seconds()}
                elif not opened:
                    raise ValueError("voice link not open")
                elif method == "play":
                    clip = self.resolve(msg["file"])
                    if not clip.sha256 or clip.sha256 != msg["sha256"]:
                        raise SessionError("clip digest mismatch", "client")
                    clip = replace(clip, utt_id=msg["utt_id"], background=msg["background"])
                    schedule = At(**msg["schedule"])
                    if msg.get("check_start"):
                        schedule = replace(schedule, before_start=lambda ident=clip.utt_id: before_start(ident))
                    result = asdict(await link.play(clip, schedule))
                elif method == "start_verdict":
                    future = checks.get(msg["utt_id"])
                    if future is not None and not future.done():
                        future.set_result(msg["allowed"] is True)
                elif method == "tool_result":
                    # A provider may wait for an acknowledgement. Keep ordered playback controls responsive.
                    task = asyncio.create_task(deliver(msg))
                    deliveries.add(task)
                    task.add_done_callback(deliveries.discard)
                    continue
                elif method == "barge":
                    await link.barge(msg["cause"])
                elif method == "suppress":
                    await link.suppress(msg["role"])
                elif method in ("hold", "conclude", "call_skipped"):
                    getattr(link, method)()
                elif method == "settle_response":
                    await link.settle_response(msg["wait_s"], msg["reason"])
                elif method == "freeze":
                    await stop_deliveries()
                    await link.freeze()
                else:
                    raise ValueError("unknown voice message")
                if opened and not closing:
                    snapshot()
                if "id" in msg:
                    wire.send("ack", id=msg["id"], result=result)
                await writer.drain()
                if closing:
                    break
        except (EOFError, ConnectionError):
            pass
        except Exception as exc:
            with contextlib.suppress(ConnectionError):
                wire.send("error", failure=_error(exc))
                await writer.drain()
        finally:
            await stop_deliveries()
            writer.close()
            if link is not None and not closing:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(link.close(), REQUEST_TIMEOUT)
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()


class RemoteVoiceLink:
    """Host proxy. Start before starting the trial clock, then register callbacks with open()."""

    def __init__(self, host: str, port: int, *, clock: Clock, token: str, info: SessionInfo):
        if host not in LOOPBACK or not token:
            raise ValueError("use an authenticated loopback connection")
        self.host, self.port, self.clock, self.info = host, port, clock, info
        self._token = token
        self._pending = {}
        self._start_checks = {}
        self._checking = set()
        self._state = Activity()
        self._uncommitted: tuple[str, ...] = ()
        self._owed: set[str | None] = set()
        self._spans: tuple[SpeechSpan, ...] = ()
        self._connected: float | None = None
        self._wire = self._receiver = self._refresh = None
        self._listener = self._tick = None
        self._sent_origin = None
        self._closing = False
        self._failure = None
        self.seq = self.n_responses = 0
        self.offset = self.rtt = 0.0
        self.clock_sync = {"periodic_misses": 0, "max_offset_age_s": 0.0}

    async def _rpc(self, method, **data):
        if self._failure:
            raise self._failure
        ident = self._wire.sent + 1
        waiter = self._pending[ident] = asyncio.get_running_loop().create_future()
        try:
            self._wire.send(method, id=ident, **data)
            budget = METHOD_TIMEOUTS.get(method, REQUEST_TIMEOUT)
            if method == "settle_response":
                budget += data["wait_s"]
            async with asyncio.timeout(budget):
                await self._wire.writer.drain()
                return await waiter
        except (TimeoutError, ConnectionError) as exc:
            raise SessionError("voice link request failed", where="send") from exc
        finally:
            self._pending.pop(ident, None)

    async def _sync(self, count):
        samples = []
        for _ in range(count):
            before = time.monotonic()
            _, stamp = await self._rpc("ping")
            after = time.monotonic()
            samples.append((after - before, stamp - (before + after) / 2))
        self.rtt, self.offset = min(samples)

    async def _periodic(self):
        last = time.monotonic()
        while True:
            await asyncio.sleep(SYNC_INTERVAL)
            try:
                await asyncio.wait_for(self._sync(3), 20)
            except (SessionError, TimeoutError):
                self.clock_sync["periodic_misses"] += 1
                ok = False
            else:
                ok = True
            age = time.monotonic() - last
            self.clock_sync["max_offset_age_s"] = max(age, self.clock_sync["max_offset_age_s"])
            if ok:
                last = time.monotonic()
            elif age >= MAX_OFFSET_AGE:
                self._fail(SessionError("voice clock synchronization expired"))
                return

    def _fail(self, exc):
        if self._failure:
            return
        self._failure = exc
        for waiter in self._pending.values():
            if not waiter.done():
                waiter.set_exception(exc)
        if self._listener and not self._closing:
            # A listener can itself be the source of the failure. Keep the first exception.
            with contextlib.suppress(Exception):
                self._listener(LinkFailed(self.clock.now(), exc))

    def _dispatch(self, callback: Callable, value: Any) -> None:
        try:
            callback(value)
        except Exception as exc:
            self._fail(exc)

    async def _check_start(self, ident):
        try:
            allowed = await self._start_checks.pop(ident)()
            self._wire.send("start_verdict", utt_id=ident, allowed=allowed)
        except Exception as error:
            self._fail(error)

    async def _receive(self):
        try:
            while True:
                msg, stamp = await self._wire.read()
                kind = msg["type"]
                if kind == "ack":
                    waiter = self._pending.get(msg["id"])
                    if waiter and not waiter.done():
                        waiter.set_result((msg["result"], stamp))
                elif kind == "error":
                    failure = dict(msg["failure"])
                    message = failure.pop("message", None)
                    raise SessionError("remote voice link failed" + (f": {message}" if message else ""), **failure)
                elif kind == "check_start":
                    # A guest read can overlap a tool reply. Keep the receiver free for acknowledgements.
                    task = asyncio.create_task(self._check_start(msg["utt_id"]))
                    self._checking.add(task)
                    task.add_done_callback(self._checking.discard)
                elif kind == "activity":
                    state = msg["state"]
                    state["input_pending"] = tuple(state["input_pending"])
                    if state["last_playback_t"] is not None:
                        state["last_playback_t"] += self._sent_origin - self.offset - self.clock.t0
                    self._state = Activity(**state)
                    self.seq, self.n_responses = msg["seq"], msg["n_responses"]
                    self._uncommitted, self._owed = tuple(msg["pending"]), set(msg["owed"])
                    delta = self._sent_origin - self.offset - self.clock.t0
                    self._spans = tuple(SpeechSpan(s["seq"], s["start_t"] + delta, s["end_t"] + delta)
                                        for s in msg["spans"])
                elif kind == "event":
                    raw = msg["event_engine_monotonic_s"]
                    ev = _event(msg["name"], msg["data"])
                    delta = self._sent_origin - self.offset - self.clock.t0
                    times = {key: round(getattr(ev, key) + delta, 3) for key in ("start_t", "end_t", "audio_start_t")
                             if getattr(ev, key, None) is not None}
                    ev = replace(ev, **times, t=round(raw - self.offset - self.clock.t0, 3),
                                 src=dict(clock=CLOCK_ENGINE, raw_t=raw, uncertainty_s=self.rtt / 2))
                    self._dispatch(self._listener, ev)
                elif kind == "tick":
                    self._connected = msg["connected"]
                    if self._tick:
                        self._dispatch(self._tick, msg["now"] - self.offset - self.clock.t0)
                else:
                    raise ValueError("unrecognized voice frame")
                if self._failure:
                    return
        except SessionError as exc:
            self._fail(exc)
        except Exception:
            self._fail(SessionError("voice link closed or malformed frame"))

    async def start(self, config: SessionConfig) -> SessionRecord:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port, limit=MAX_FRAME_BYTES + 1), REQUEST_TIMEOUT)
        except OSError as exc:
            raise SessionError("voice engine unavailable", where="connect") from exc
        self._wire = _Wire(reader, writer, "host")
        self._receiver = asyncio.create_task(self._receive())
        try:
            self._wire.send("hello", token=self._token)
            await self._sync(5)
            result, _ = await self._rpc("start", config=asdict(config))
            self._connected = result["connected"]
            info = result["info"]
            info["audio_in"] = AudioFormat(**info["audio_in"])
            info["policy"] = TrialPolicy(**info["policy"])
            if SessionInfo(**info) != self.info:
                raise SessionError("voice engine configuration mismatch", "client", where="setup")
            self._refresh = asyncio.create_task(self._periodic())
            record = result["record"]
            record["tools"] = tuple(record["tools"])
            return SessionRecord(**record)
        except BaseException:
            await self._disconnect()
            raise

    def open(self, listener: Callable[[LinkEvent], None], on_tick: Callable[[float], None] | None = None) -> None:
        """Register host callbacks and align playback to the host trial origin."""
        self._listener, self._tick = listener, on_tick
        if self._failure:
            raise self._failure
        self._sent_origin = self.clock.t0 + self.offset
        self._wire.send("open", origin=self._sent_origin)

    def connection_seconds(self) -> float | None:
        """Return the engine's most recent connection meter reading."""
        return self._connected

    def speech_spans(self) -> list[SpeechSpan]:
        """Return playback intervals on the host trial clock."""
        return list(self._spans)

    def uncommitted_input(self) -> list[str]:
        """Return heard utterances still awaiting input commitment."""
        return list(self._uncommitted)

    def speech_owed(self, response_id: str | None) -> bool:
        """Report the engine's playback decision for a completion."""
        return response_id in self._owed

    def activity(self) -> Activity:
        return self._state

    def latest_seq(self) -> int:
        return max(0, self.seq - 1)

    async def play(self, clip: UserClip, schedule: At) -> Receipt:
        if not clip.file or not clip.sha256:
            raise ValueError("remote playback requires a manifest clip")
        if schedule.before_start:
            self._start_checks[clip.utt_id] = schedule.before_start
        data, _ = await self._rpc("play", file=clip.file, sha256=clip.sha256, utt_id=clip.utt_id,
                                  background=clip.background, check_start=schedule.before_start is not None,
                                  schedule=asdict(replace(schedule, before_start=None)))
        return Receipt(**data)

    async def tool_result(self, result: ToolResult, observation: Observation | None = None, *, respond: bool = True) -> ToolDelivery:
        delivery, _ = await self._rpc("tool_result", result=asdict(result), respond=respond,
                                      observation=asdict(observation) if observation is not None else None)
        return delivery

    async def barge(self, cause: str) -> None:
        await self._rpc("barge", cause=cause)

    async def suppress(self, role: str) -> None:
        await self._rpc("suppress", role=role)

    def hold(self) -> None:
        self._wire.send("hold")

    def conclude(self) -> None:
        if not self._failure:
            self._wire.send("conclude")

    def call_skipped(self) -> None:
        self._wire.send("call_skipped")

    async def settle_response(self, wait_s: float, reason: str) -> None:
        await self._rpc("settle_response", wait_s=wait_s, reason=reason)

    async def freeze(self) -> None:
        await self._rpc("freeze")
        pending = tuple(self._checking)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    async def _disconnect(self):
        self._closing = True
        tasks = [task for task in (self._refresh, self._receiver, *self._checking) if task]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._wire:
            self._wire.writer.close()
            with contextlib.suppress(ConnectionError):
                await self._wire.writer.wait_closed()

    async def close(self) -> Usage:
        self._closing = True
        try:
            if self._failure is not None and not isinstance(self._failure, SessionError):
                return Usage(complete=False)
            result, _ = await self._rpc("close")
            self._connected = result["connected"]
            return Usage(**result["usage"])
        finally:
            await self._disconnect()


async def _serve_once(control, token, session_factory, audio, resolve, output):
    from .link import LocalVoiceLink

    session = session_factory()
    LocalVoiceLink.validate_audio(session.info, audio)

    def factory(clock):
        return LocalVoiceLink.from_profile(session, clock, audio, output)

    server = await VoiceLinkServer(factory, resolve, token=token).listen()
    async with server:
        control.send((server.sockets[0].getsockname()[1], session.info))
        # EOF also stops the engine if its parent disappears.
        with contextlib.suppress(EOFError):
            await asyncio.to_thread(control.recv_bytes)


def _engine_main(control, *args):
    with control:
        try:
            with recording_refusals():  # a refused connection is reported with the server's own reason
                asyncio.run(_serve_once(control, *args))
        except Exception as exc:
            with contextlib.suppress(OSError):
                control.send((None, _error(exc)))


def _stop_engine(process):
    process.join(5)
    if process.is_alive():
        process.terminate()
        process.join(2)
    if process.is_alive():
        process.kill()
        process.join()
    process.close()


@contextlib.asynccontextmanager
async def voice_process(session_factory, audio, resolve, out_dir):
    """Start one engine using spawn-safe factories. The host never constructs the session."""
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    token = secrets.token_hex(32)
    process = ctx.Process(target=_engine_main, name="duplexcua-voice",
                          args=(child, token, session_factory, audio, resolve, Path(out_dir)))
    link = None
    try:
        process.start()
        child.close()
        try:
            if not await asyncio.to_thread(parent.poll, REQUEST_TIMEOUT):
                raise SessionError("voice engine startup timeout", where="connect")
            port, info = parent.recv()
        except (OSError, EOFError):
            raise SessionError("voice engine exited during startup", where="connect") from None
        if port is None:
            raise SessionError("voice engine initialization failed", **info)
        link = RemoteVoiceLink("127.0.0.1", port, clock=Clock(), token=token, info=info)
        yield link
    finally:
        try:
            if link is not None and link._wire is not None and not link._closing:
                await link._disconnect()
        finally:
            child.close()
            parent.close()
            if process.pid is not None:
                await asyncio.to_thread(_stop_engine, process)
