"""The voice link: the agent's ears and mouth during one trial.

A link owns everything that happens where the audio is: the user audio track and its pacing, simulated
playback of the agent's audio, barge-in handling, the timing of response requests, delivery evidence and usage
totals. It consumes an :class:`~duplexcua.api.AgentSession` and reports
:class:`~duplexcua.runner.events.LinkEvent` objects to one listener. The trial runner never talks to the session
directly.

Events are delivered by a synchronous callback, in the task that produced them: the link's state and the
listener's view of it change together, with no other task running in between.

The trial has one tick. Every ``tick_s`` the link advances playback and then calls the trial's ``on_tick`` with
the same time, so the rules that read "is the agent still speaking" see the playback state of that very
instant; a response request that is due is sent after them.
"""
from __future__ import annotations

import asyncio
import contextlib
import time
import hashlib
import wave
from pathlib import Path
from dataclasses import dataclass, replace
from typing import Callable, Literal

from duplexcua.api import (At, Receipt, TrialClock, VoiceLink, AudioProfile, AgentEvent, AgentSession, AudioEnd, AudioOut, ClockAnchor, InputCommitted, InputTranscript,
                           Notice, Observation, OutputTranscript, ProviderError, ResponseAnnounced, ResponseDone,
                           ResponseStarted, SessionClosed, SessionConfig, SessionError, SessionInfo, SessionRecord,
                           SpeechStarted, SpeechStopped, ToolCallCancelled, ToolCallEvent, ToolDelivery, ToolResult,
                           ToolResultAcknowledged, Usage, UsageUpdate)
from duplexcua.audio.clips import UserClip
from duplexcua.audio.player import BudgetPlayer, ElapsedPlayer, EndReason, PlayItem
from duplexcua.audio.queue import QueueTrack, RelativePump
from duplexcua.audio.pump import AudioPump, ChunkSent
from duplexcua.audio.receipts import TranscriptReceipts
from duplexcua.audio.track import TimelineTrack

from .events import (Activity, AgentSpeech, AudioDelivered, ClipEvent, Diagnostic, InputReceived, InputTranscribed, LinkEvent,
                     LinkFailed,
                     PlaybackEnded, PlaybackStarted, ProviderErrorSeen, ResponseBegan, ResponseEnded, ResponseIdle,
                     SpeechDetected, ToolCallIssued, ToolCallWithdrawn)
from .gate import ResponseGate, response_gate
from .output import SpeechSpan, output_strategy
from .output.elapsed import ResponseSegments, StreamRuns, TurnSegments

UNIT_S = 1.0  # an audio unit: ``audio_delivered.unit`` is the chunk end minus this
CANCEL_POLL_S = 0.05
PERIOD_EPSILON = 1e-9
MIN_SPEECH_MS = 160  # shortest speech segment assumed when its end position has to be estimated
BARGE_MODES = ("vad", "vad+track")
# Queued speech: what proves delivery, by who detects the user's turn; and how output audio is segmented for
# elapsed-time playback, by how the protocol delimits it (None: the server's items are played as they are).
RECEIPT_RULES = {"stream": "delta", "session": "anchored", "sent": "lagged"}
QUEUED_SEGMENTERS = {("server", "item_done"): None, ("stream", "exhaustion"): "runs_wall",
                     ("stream", "item_done"): "runs_stream", ("per_response", "exhaustion"): "segments",
                     ("per_response", "response_done"): "turns"}


@dataclass(frozen=True)
class LinkSettings:
    """The platform's parameters of a link.

    ``chunk_s``: how much audio the pump takes per step; None takes one session frame. ``barge_mode``: ``vad``
    interrupts playback when the agent stack reports user speech; ``vad+track`` also interrupts on the first
    chunk that carries a new user voice. ``delivered_every_s``: an ``audio_delivered`` event is written at least
    this often.
    """

    chunk_s: float | None = None
    tick_s: float = 0.01
    barge_mode: Literal["vad", "vad+track"] = "vad"
    delivered_every_s: float = 1.0
    response_gate: str = "idle"
    player: str = "session"
    transcript_rule: str | None = None
    segmenter: str | None = None
    barge_action: str = "session"
    provider_errors: str = "session"
    audio_directory: Path | None = None


@dataclass
class _Utterance:
    end_t: float
    background: bool
    delivered: bool = False


@dataclass
class _Response:
    seq: int
    started_raw: float
    calls: int = 0


@dataclass
class _Item:
    response_id: str | None
    samples: int = 0


class LocalVoiceLink:
    """A link that runs in the runner's process, on a timeline track."""

    @staticmethod
    def validate_audio(info: SessionInfo, audio: AudioProfile) -> None:
        """Reject an incompatible playback or delivery strategy before paying for a session."""
        if audio.provider_errors not in ("session", "retry"):
            raise ValueError(f"unknown provider error rule {audio.provider_errors!r}")
        response_gate(audio.response_gate)
        if audio.track == "queue":
            if audio.player != "elapsed":
                raise ValueError(f"incompatible player {audio.player!r} for {audio.track}")
            if info.policy.queued_barge not in ("session", "local", "cancel"):
                raise ValueError(f"unknown barge action {info.policy.queued_barge!r}")
            if info.policy.queued_response_gate is not None:
                response_gate(info.policy.queued_response_gate)
            if info.turn_detection == "transcript":
                if info.input_timing not in RECEIPT_RULES:
                    raise ValueError(f"unsupported queued delivery for {info.protocol}: its input transcripts "
                                     f"have no declared timing (SessionInfo.input_timing)")
            elif info.turn_detection != "server":
                raise ValueError(f"unsupported queued delivery for {info.protocol}: no delivery rule for "
                                 f"turn detection {info.turn_detection!r}")
            if (info.output_items, info.output_end) not in QUEUED_SEGMENTERS:
                raise ValueError(f"unsupported queued playback for {info.protocol}: no elapsed-time strategy "
                                 f"for output {info.output_items!r} ended by {info.output_end!r}")
        elif audio.player != "session":
            raise ValueError(f"incompatible player {audio.player!r} for {audio.track}")

    @classmethod
    def from_profile(cls, session: AgentSession, clock: TrialClock, audio: AudioProfile, out_dir: Path):
        """Select a compatible pump, delivery rule and player in the process that holds the session."""
        cls.validate_audio(session.info, audio)
        strategy = (audio.track, audio.pacing, audio.resampler, audio.delivery_rule)
        if strategy == ("queue", "relative", "ratecv", "vad_confirmed"):
            track = QueueTrack(guard_s=audio.guard_after_background_s)
        elif strategy == ("timeline", "absolute", "sinc96", "sent"):
            track = TimelineTrack()
        else:
            raise ValueError(f"incompatible audio strategies {strategy}")
        info, queued = session.info, audio.track == "queue"
        receipts = queued and info.turn_detection == "transcript"
        settings = LinkSettings(chunk_s=audio.chunk_s, tick_s=audio.tick_s, barge_mode=audio.barge_mode,
                                delivered_every_s=audio.delivered_every_s,
                                response_gate=(queued and info.policy.queued_response_gate) or audio.response_gate,
                                transcript_rule=RECEIPT_RULES[info.input_timing] if receipts else None,
                                segmenter=QUEUED_SEGMENTERS[info.output_items, info.output_end] if queued else None,
                                barge_action=info.policy.queued_barge if queued else "session",
                                provider_errors=audio.provider_errors,
                                player=audio.player, audio_directory=out_dir / "played" if audio.keep_audio else None)
        return cls(session, clock=clock, track=track, settings=settings)

    def __init__(self, session: AgentSession, *, clock: TrialClock, track: TimelineTrack | QueueTrack,
                 settings: LinkSettings = LinkSettings(), gate: ResponseGate | None = None):
        if settings.barge_mode not in BARGE_MODES:
            raise ValueError(f"unknown barge mode {settings.barge_mode!r}")
        self.session, self.info = session, session.info
        self.clock, self.track, self.settings = clock, track, settings
        self.gate = gate or response_gate(settings.response_gate)
        self.rate = self.info.audio_out_rate
        self.chunk_s = settings.chunk_s or self.info.audio_in.frame_ms / 1000
        self.tick_s = settings.tick_s
        self.output = None if settings.player == "elapsed" else output_strategy(self)
        self.player = (self.output.player if self.output is not None
                       else BudgetPlayer(self.rate, self._playback_started, self._playback_ended))
        self._transcripts: dict[str, str] = {}
        self._pcm: dict[str, bytearray] = {}
        self._awaiting_idle = set()
        self._next_delivery = 0.0
        self.receipts = None
        self.segments = None
        if settings.player == "elapsed":
            self.player = ElapsedPlayer(self.rate, self._playback_started, self._playback_ended)
            if settings.transcript_rule:
                self.receipts = TranscriptReceipts(settings.transcript_rule, self.track.deliveries)
            if settings.segmenter == "segments":
                self.segments = ResponseSegments(self.player)
            elif settings.segmenter == "turns":
                self.segments = TurnSegments(self.player)
            elif settings.segmenter is not None:
                self.segments = StreamRuns(self.player, lambda item: self.begin_response(item, kind="voice"),
                                           gap_clock=settings.segmenter.removeprefix("runs_"))
        self._announced: set[str] = set()  # responses the server announced that have not started
        self._open: set[str] = set()  # responses that have started and not ended
        self._deferred_calls: dict[str | None, int] = {}  # call id -> announcements (dispatch=False) not issued
        self._listener: Callable[[LinkEvent], None] = lambda ev: None
        self._on_tick: Callable[[float], None] | None = None
        self._tasks: list[asyncio.Task] = []
        self._receiver: asyncio.Task | None = None
        self._utterances: dict[str, _Utterance] = {}
        self._responses: dict[str, _Response] = {}
        self._items: dict[str, _Item] = {}
        self._pending_speech: dict[str, AgentSpeech] = {}  # complete items that have not started playing
        self._muted: set[str | None] = set()  # responses whose audio is no longer played
        self._results_pending: set[str] = set()  # results sent since the last response began
        self._active: str | None = None
        self._requested = False
        self._continuation_pending = False
        self._user_speaking = False
        self._inputs: dict[str | None, list[int | None]] = {}  # detected turns not in the context: [start, end]
        self._stopped = False
        self._calls_open = 0
        self._held = self._failed = self._concluded = False
        self._seq = 0
        self._previous_speech: tuple[str, ...] = ()
        self._speech_start_ms: int | None = None
        self._last_playback_t: float | None = None
        self.total_cost: float | None = None
        self.n_responses = 0

    # ------------------------------------------------------------------ lifecycle
    async def start(self, config: SessionConfig) -> SessionRecord:
        return await self.session.start(config)

    def open(self, listener: Callable[[LinkEvent], None],
             on_tick: Callable[[float], None] | None = None) -> None:
        self._listener, self._on_tick = listener, on_tick
        audio = self.info.audio_in
        pump = AudioPump(clock=self.clock, track=self.track, send=self.session.send_audio,
                         sample_rate=audio.sample_rate, frame_ms=audio.frame_ms, chunk_s=self.chunk_s,
                         min_gap_s=audio.min_gap_ms / 1000, on_chunk=self._chunk_sent)
        if isinstance(self.track, QueueTrack):
            pump = RelativePump(self)
        self._receiver = asyncio.create_task(self._guard(self._receive()))
        self._tasks = [asyncio.create_task(self._guard(pump.run())), self._receiver,
                       asyncio.create_task(self._guard(self._playback()))]

    async def _guard(self, work) -> None:
        try:
            await work
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            self._fail(exc)

    def _fail(self, exc: BaseException) -> None:
        if not self._failed:
            self._failed = True
            self._emit(LinkFailed(self.clock.now(), error=exc))

    def _emit(self, event: LinkEvent) -> None:
        self._listener(event)

    def emit(self, event: LinkEvent) -> None:
        """Report an event to the listener (for output strategies)."""
        self._listener(event)

    def response_seq(self, response_id: str | None) -> int | None:
        return self._response_seq(response_id)

    def begin_response(self, response_id: str, *, kind: str = "model", t: float | None = None,
                       requested: bool = False) -> int:
        """Register a response an output strategy found itself (a voice run) and report its start. Such a
        response does not count as the model's response in progress."""
        raw = self.clock.raw() if t is None else t
        self._responses[response_id] = _Response(self.latest_seq(), raw)
        seq = self._responses[response_id].seq
        self._emit(ResponseBegan(self.clock.now() if t is None else round(t, 3), response_id=response_id, seq=seq,
                                 requested=requested, kind=kind))
        return seq

    def end_response(self, response_id: str, *, status: str, t: float | None = None, kind: str = "model",
                     latency_from: float | None = None) -> None:
        """Report the end of a response registered with :meth:`begin_response`."""
        response = self._responses[response_id]
        raw = self.clock.raw() if t is None else t
        self.n_responses = len(self._responses)
        self._emit(ResponseEnded(
            self.clock.now() if t is None else round(t, 3), response_id=response_id, seq=response.seq, status=status,
            n_tool_calls=response.calls, kind=kind,
            extra={"stage": "idle"} if self.segments else {},
            latency_s=round(raw - (response.started_raw if latency_from is None else latency_from), 3)))

    def connection_seconds(self) -> float | None:
        """How long the session's connection has been open, when the session counts it."""
        return self.session.connection_seconds()

    def speech_spans(self) -> list[SpeechSpan]:
        """The agent's speech as playback saw it (output strategies only)."""
        return list(self.output.speech_spans(self.clock.raw())) if self.output is not None else []

    def call_skipped(self) -> None:
        """A tool call the model issued will not be answered (it was withdrawn before it ran)."""
        self._calls_open = max(0, self._calls_open - 1)

    def hold(self) -> None:
        self._held = True

    def conclude(self) -> None:
        """The trial's outcome is decided. A session that cannot cancel a response stops at once: what it
        still sends is not processed."""
        self._held = True
        self._concluded = not self.info.policy.cancel_at_end

    async def settle_response(self, wait_s: float, reason: str) -> None:
        if self._active is None and not self._requested:
            return
        try:
            await self.session.cancel_response()
        except SessionError as exc:
            self._emit(Diagnostic(self.clock.now(), name="cancel_failed", data={
                "response_id": self._active or "requested", "reason": reason, "error": f"{type(exc).__name__}: {exc}"}))
            return
        deadline = self.clock.raw() + wait_s
        while ((self._active is not None or self._requested) and self.clock.raw() < deadline
               and not self._receiver.done()):
            await asyncio.sleep(CANCEL_POLL_S)

    async def freeze(self) -> None:
        self._held = True
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        if self.output is not None:
            self.output.freeze(self.clock.raw())
        else:
            self.player.stop(self.clock.raw())
        if not self._stopped:
            self._stopped = True
            for event in await self.session.stop():
                await self._on_event(event)

    async def close(self) -> Usage:
        with contextlib.suppress(asyncio.CancelledError):
            await self.freeze()
        return await self.session.close()

    # ------------------------------------------------------------------ state
    def activity(self) -> Activity:
        return Activity(
            playing=self.player.playing,
            response_active=self._active is not None or bool(self._open) or bool(self._announced),
            response_requested=self._requested, continuation_pending=self._continuation_pending,
            user_speaking=self._user_speaking or bool(self._inputs), calls_open=self._calls_open,
            output_pending=self.output is not None and self.output.output_pending(),
            input_pending=tuple(u for u, x in self._utterances.items() if not x.delivered and not x.background),
            last_playback_t=self._last_playback_t)

    def _input_voices(self, start_ms: int | None, end_ms: int | None) -> dict[str, list[str]]:
        """``utt_ids`` of a turn the session segmented itself: the utterances voiced in its span."""
        if self.info.turn_detection != "client" or start_ms is None or end_ms is None:
            return {}
        rate = self.track.sample_rate
        return {"utt_ids": self.track.voices_in(start_ms * rate // 1000, end_ms * rate // 1000)}

    def uncommitted_input(self) -> list[str]:
        """The user's utterances the agent stack has detected but not yet put into the model's context: voiced
        in the turn still being spoken or in one being committed."""
        now = round(self.clock.raw() * self.track.sample_rate)
        spans = sorted(self._inputs.values(), key=lambda span: span[1] is not None)
        voiced = [u for start, end in spans for u in self.track.voices_in(start, now if end is None else end)]
        return list(dict.fromkeys(u for u in voiced if u in self._utterances and not self._utterances[u].background))

    def speech_owed(self, response_id: str | None) -> bool:
        """Whether a completion declared by ``response_id`` should still wait for speech."""
        return self.output is not None and self.output.speech_owed(response_id)

    @property
    def seq(self) -> int:
        """Number of ``audio_delivered`` events so far."""
        return self._seq

    def latest_seq(self) -> int:
        """``seq`` of the newest ``audio_delivered`` event (0 before the first)."""
        return max(0, self._seq - 1)

    # ------------------------------------------------------------------ audio in
    async def play(self, clip: UserClip, schedule: At) -> Receipt:
        end_t = schedule.end_t if schedule.end_t is not None else round(schedule.start_t + clip.duration_s, 3)
        if isinstance(self.track, QueueTrack):
            if schedule.role == "nudge" and (self._calls_open or schedule.role in self.track.suppressed):
                return Receipt(clip.utt_id, schedule.start_t, end_t, queued=False)
            self.track.enqueue(clip, schedule.role, schedule.pause_after_s, schedule.before_start)
            self._emit(ClipEvent(self.clock.now(), clip.utt_id, schedule.role, "queued",
                                 {"clip": {"file": clip.file, "sha256": clip.sha256}}))
        else:
            self.track.place(clip, schedule.start_t)
        self._utterances[clip.utt_id] = _Utterance(end_t, clip.background)
        return Receipt(clip.utt_id, schedule.start_t, end_t)

    async def suppress(self, role: str) -> None:
        if isinstance(self.track, QueueTrack):
            self.track.suppressed.add(role)

    def drop_clip(self, d):
        self._utterances.pop(d.utt_id, None)
        self._emit(ClipEvent(self.clock.now(), d.utt_id, d.role, "dropped"))

    def block_sent(self, parts, stream_ms, end_s, now):
        speech, completed = [], []
        for d, count in parts:
            if d.offset == 0:
                self._emit(ClipEvent(now, d.utt_id, d.role, "clip"))
            voiced, first, onset = self.track.record(d, count, stream_ms, now)
            if first:
                self._emit(ClipEvent(onset, d.utt_id, d.role, "voice"))
                self._emit(ClipEvent(now, d.utt_id, d.role, "first_chunk"))
            if voiced:
                speech.append(d.utt_id)
            if d.offset * 2 == len(d.pcm):
                completed.append(d.utt_id)
        if speech or completed or self._previous_speech or self._seq == 0 or end_s >= self._next_delivery:
            self._emit(AudioDelivered(now, self._seq, round(end_s - UNIT_S, 6), tuple(speech), tuple(completed),
                                      round(now - end_s, 3)))
            self._seq += 1
            self._next_delivery = end_s + self.settings.delivered_every_s
        self._previous_speech = tuple(speech)

    def end_clip(self, d):
        d.sent = True
        origin = self.clock.t0
        fields = {"sent_samples": d.offset, "sample_engine_monotonic_s": origin + d.media_end,
                  "last_voiced_sample_engine_monotonic_s": origin + d.voice_end if d.voice_end is not None else None}
        background = d.role == "background"
        if background:
            fields.update(completed=True, total_samples=len(d.pcm) // 2)
        self._emit(ClipEvent(d.media_end, d.utt_id, d.role, "background_sent" if background else "sent", fields))
        self._confirm(d)

    def _check_receipts(self) -> None:
        for delivery in self.track.deliveries.values():
            if not delivery.confirmed and delivery.role != "background":
                self._confirm(delivery, allow_open=False)

    def _confirm(self, d, *, allow_open=True):
        extra = {}
        if self.receipts and d and not d.confirmed and d.role != "background":
            extra = self.receipts.evidence(d, allow_open=allow_open)
            if extra is None:
                return
        if d and d.ready() and not d.confirmed:
            d.confirmed = True
            self._utterances[d.utt_id].delivered = True
            self._emit(InputReceived(self.clock.now(), extra={
                **extra, "delivery": "full", "event_id": d.utt_id, "utt_id": d.utt_id, "item_ids": d.vad_items,
                "received": {"first": [d.utt_id], "complete": [d.utt_id]}}))

    def _periodic(self, chunk: ChunkSent) -> bool:
        """Whether the chunk is due for a periodic ``audio_delivered``: every n-th chunk when the period is a
        whole number of chunks, else the first chunk and every chunk that ends in a new period."""
        every = self.settings.delivered_every_s
        per_period = every / self.chunk_s
        if abs(per_period - round(per_period)) < PERIOD_EPSILON:
            return chunk.index % round(per_period) == 0
        return chunk.index == 0 or (int(chunk.end_s / every + PERIOD_EPSILON)
                                    > int((chunk.end_s - self.chunk_s) / every + PERIOD_EPSILON))

    async def _chunk_sent(self, chunk: ChunkSent) -> None:
        completed = [u for u, x in self._utterances.items() if not x.delivered and x.end_t <= chunk.end_s + 1e-6]
        for utt_id in completed:
            self._utterances[utt_id].delivered = True
        if self._periodic(chunk) or chunk.speech != self._previous_speech or completed:
            self._emit(AudioDelivered(self.clock.now(), seq=self._seq, unit=round(chunk.end_s - UNIT_S, 3),
                                      speech=chunk.speech, completed=tuple(completed),
                                      lag_s=round(self.clock.raw() - chunk.end_s, 3)))
            self._seq += 1
        if self.settings.barge_mode == "vad+track" and any(
                u not in self._previous_speech and not self._utterances[u].background for u in chunk.speech):
            await self.barge("track")
        self._previous_speech = chunk.speech

    # ------------------------------------------------------------------ audio out
    async def _playback(self) -> None:
        while True:
            await asyncio.sleep(self.settings.tick_s)
            await self.tick(self.clock.raw())

    async def tick(self, now: float) -> None:
        """One tick of the trial at ``now``: playback advances, the trial's rules run on the result, and a
        protocol that polls its response gate asks for the response that is due."""
        if self.output is not None:
            self.output.tick(now)
            played = self.output.last_playback_t(now)
            if played is not None:
                self._last_playback_t = played
        else:
            if self.receipts and self.receipts.advance(now):
                self._check_receipts()
            if isinstance(self.segments, StreamRuns):
                self.segments.tick(now)
            self.player.advance(now)
            if self.player.playing:
                self._last_playback_t = now
        if self._awaiting_idle and not self.player.playing:
            for rid in sorted(self._awaiting_idle):
                if not self._calls_open:
                    self._emit(ResponseIdle(now, rid))
            self._awaiting_idle.clear()
        if self._on_tick is not None:
            self._on_tick(now)
        # A deferred batch is reconsidered on tool acknowledgement or response end.
        # User speech ending alone does not ask the model for another response.
        if self.info.policy.gate_poll:
            await self._maybe_request()

    def _playback_started(self, item: PlayItem) -> None:
        self._emit(PlaybackStarted(self.clock.now(), item_id=item.item_id, response_id=item.response_id,
                                   seq=item.seq))
        speech = self._pending_speech.pop(item.item_id, None)
        if speech is not None:
            self._emit(AgentSpeech(self.clock.now(), item_id=speech.item_id, response_id=speech.response_id,
                                   seq=speech.seq, text=speech.text, status=speech.status,
                                   duration_s=speech.duration_s, audio_start_t=item.start_t))

    def _playback_ended(self, item: PlayItem, reason: EndReason, cause: str | None) -> None:
        extra = {}
        if isinstance(self.player, ElapsedPlayer):
            interrupted = reason != "finished"
            text = self.segments.ended(item) if self.segments else self._transcripts.pop(item.item_id, "")
            extra.update(transcript=text, interrupted=interrupted, timing_unknown=interrupted)
            if isinstance(self.segments, StreamRuns):
                extra.update(played_text=text, timing_unknown=False)
            if self.segments and item.played and text:
                self._emit(AgentSpeech(self.clock.now(), item_id=item.item_id, response_id=item.response_id,
                                       seq=item.seq, text=text, duration_s=item.played / self.rate,
                                       audio_start_t=item.start_t))
            self._pending_speech.pop(item.item_id, None)
        if item.item_id in self._pcm:
            name = hashlib.sha256(item.item_id.encode()).hexdigest() + ".wav"
            directory = self.settings.audio_directory
            directory.mkdir(parents=True, exist_ok=True)
            with wave.open(str(directory / name), "wb") as wav:
                wav.setparams((1, 2, self.rate, 0, "NONE", ""))
                wav.writeframes(self._pcm.pop(item.item_id)[:2 * int(item.played)])
            extra["audio_file"] = str(Path(directory.name) / name)
            extra.setdefault("interrupted", reason == "interrupted")
        self._emit(PlaybackEnded(self.clock.now(), item_id=item.item_id, response_id=item.response_id, seq=item.seq,
                                 extra=extra,
                                 reason=reason, cause=cause, start_t=item.start_t,
                                 played_ms=item.played_ms(self.rate), received_ms=item.received_ms(self.rate)))
        if isinstance(self.segments, StreamRuns):
            self.end_response(item.item_id, status="completed" if reason == "finished" else "cancelled", kind="voice")
            self._awaiting_idle.add(item.item_id)

    async def barge(self, cause: str) -> None:
        if self.info.interruption not in ("truncate", "local") or not self.info.policy.barge_cut:
            return
        if self._active is not None:
            self._muted.add(self._active)  # the server cancels the response in progress
        heard = self.player.interrupt(self.clock.raw(), cause)
        truncate = self.info.interruption == "truncate" and self.settings.barge_action == "session"
        if self.settings.barge_action == "cancel" and self._open:
            try:
                await self.session.cancel_response()
            except (SessionError, ConnectionError, TimeoutError):
                self._emit(Diagnostic(self.clock.now(), name="cancel_send_failed"))
        for item in heard:
            self._muted.add(self._items[item.item_id].response_id if item.item_id in self._items
                            else item.response_id)
            if not item.started and item.item_id in self._pending_speech:
                speech = self._pending_speech.pop(item.item_id)
                self._emit(AgentSpeech(**{**speech.__dict__, "t": self.clock.now()}))
        if truncate:
            await self.session.interrupt(heard)
            for item in heard:
                if item.started:
                    self._emit(Diagnostic(self.clock.now(), name="audio_truncate", data={
                        "item_id": item.item_id, "audio_end_ms": item.played_ms, "cause": cause}))
                else:
                    self._emit(Diagnostic(self.clock.now(), name="audio_item_dropped",
                                          data={"item_id": item.item_id, "cause": cause}))
        else:  # nothing is sent: every item is dropped here, heard in part or not at all
            for item in heard:
                self._emit(Diagnostic(self.clock.now(), name="audio_item_dropped",
                                      data={"item_id": item.item_id, "cause": cause}))

    # ------------------------------------------------------------------ session events
    async def _receive(self) -> None:
        async for event in self.session.events():
            if not self._concluded:
                await self._on_event(event)
            elif self.info.policy.record_after_outcome:
                self._record_late(event)
        self._fail(SessionError("the session's event stream ended before the trial ended", "infra"))

    def _record_late(self, ev: AgentEvent) -> None:
        """An event that arrived after the outcome was decided: recorded, not acted on."""
        if isinstance(ev, ResponseDone):
            response = self._responses.setdefault(ev.response_id, _Response(self.latest_seq(), self.clock.raw()))
            self.n_responses = len(self._responses)
            self._emit(ResponseEnded(
                self.clock.now(), response_id=ev.response_id, seq=response.seq, status=ev.status,
                details=ev.details, usage=ev.usage, total_cost=self.total_cost, n_tool_calls=response.calls,
                latency_s=round(self.clock.raw() - response.started_raw, 3), error=ev.error, failure=ev.failure,
                extra=ev.extra))
        elif isinstance(ev, ProviderError):
            self._emit(ProviderErrorSeen(self.clock.now(), data=ev.data, error=ev.error))
        failure = getattr(ev, "failure", None)
        if failure is not None:
            self._fail(failure)

    def _response_seq(self, response_id: str | None) -> int | None:
        response = self._responses.get(response_id)
        return response.seq if response else None

    async def _on_event(self, ev: AgentEvent) -> None:
        if self.segments is not None:
            ev = self.segments.prepare(ev, self.clock.raw())
            if ev is None:
                return
        if self.output is not None and await self.output.on_event(ev):
            return
        if isinstance(ev, SpeechStarted):
            self._user_speaking = True
            if self.info.turn_detection == "transcript":
                return  # the user's turn as the input transcript shows it: no detection event, no barge-in
            raw = self.clock.raw()
            rate = self.track.sample_rate
            ms = ev.audio_ms
            if ms is None and ev.lag_s is not None:
                ms = max(0, round((raw - ev.lag_s) * 1000))
            position = None if ms is None else ms * rate // 1000
            self._emit(SpeechDetected(
                self.clock.now(), started=True, item_id=ev.item_id, audio_ms=ms,
                utt_ids=() if position is None else tuple(self.track.voices_in(position, round(raw * rate))),
                detect_delay_s=None if ms is None else round(raw - ms / 1000, 3),
                server_item_id=ev.server_item_id))
            self._speech_start_ms = ms
            if self.info.turn_detection == "client" and position is not None:
                self._inputs[ev.item_id] = [position, None]
            if isinstance(self.track, QueueTrack):
                self.track.vad_start(ev.item_id)
                if self.track.background or raw <= self.track.guard_until:
                    return
            await self.barge("speech_started")
        elif isinstance(ev, SpeechStopped):
            self._user_speaking = False
            if self.info.turn_detection == "transcript":
                return
            ms = ev.audio_ms
            if ms is None and ev.lag_s is not None:
                ms = max((self._speech_start_ms or 0) + MIN_SPEECH_MS,
                         max(0, round((self.clock.raw() - ev.lag_s) * 1000)))
            self._emit(SpeechDetected(self.clock.now(), started=False, item_id=ev.item_id, audio_ms=ms,
                                      server_item_id=ev.server_item_id))
            if isinstance(self.track, QueueTrack):
                self._confirm(self.track.vad_stop(ev.item_id, ms))
            if ev.commit_pending and ev.item_id in self._inputs and ms is not None:
                self._inputs[ev.item_id][1] = ms * self.track.sample_rate // 1000
            else:
                self._inputs.pop(ev.item_id, None)
        elif isinstance(ev, ResponseAnnounced):
            self._announced.add(ev.announcement_id)
        elif isinstance(ev, ResponseStarted):
            self._responses[ev.response_id] = _Response(self.latest_seq(), self.clock.raw())
            requested = self._requested if ev.requested is None else ev.requested
            self._active, self._requested, self._continuation_pending = ev.response_id, False, False
            self._results_pending.clear()
            self._open.add(ev.response_id)
            self._announced.discard(ev.announcement_id)
            self._emit(ResponseBegan(self.clock.now(), response_id=ev.response_id,
                                     seq=self._responses[ev.response_id].seq, requested=requested, kind=ev.kind))
        elif isinstance(ev, AudioOut):
            n = len(ev.pcm) // 2
            item = self._items.setdefault(ev.item_id, _Item(ev.response_id))
            item.samples += n
            if ev.response_id not in self._muted:
                if self.settings.audio_directory is not None:
                    self._pcm.setdefault(ev.item_id, bytearray()).extend(ev.pcm)
                self.player.feed(ev.item_id, ev.response_id, self._response_seq(ev.response_id), n)
        elif isinstance(ev, AudioEnd):
            if not isinstance(self.player, ElapsedPlayer):
                self.player.mark_done({ev.item_id})
        elif isinstance(ev, OutputTranscript):
            if isinstance(self.player, ElapsedPlayer) and ev.item_id and ev.response_id not in self._muted:
                self._transcripts[ev.item_id] = (ev.text if ev.final else
                                                 self._transcripts.get(ev.item_id, "") + ev.text)
            if ev.final and (not isinstance(self.player, ElapsedPlayer) or ev.response_id not in self._muted):
                self._speech_complete(ev)
        elif isinstance(ev, ToolCallEvent):
            announced = ev.dispatch and self._deferred_calls.get(ev.call.call_id, 0) > 0
            if not announced and ev.call.response_id in self._responses:
                self._responses[ev.call.response_id].calls += 1
            if ev.dispatch:
                if announced:
                    self._deferred_calls[ev.call.call_id] -= 1
                self._calls_open += 1
            else:
                self._deferred_calls[ev.call.call_id] = self._deferred_calls.get(ev.call.call_id, 0) + 1
            self._emit(ToolCallIssued(self.clock.now(), call=ev.call, seq=self._response_seq(ev.call.response_id),
                                      dispatch=ev.dispatch, announced=announced))
        elif isinstance(ev, ToolCallCancelled):
            self._emit(ToolCallWithdrawn(self.clock.now(), call_id=ev.call_id))
        elif isinstance(ev, InputTranscript):
            if self.receipts:
                if self.receipts.append(ev, self.clock.raw()):
                    self.player.interrupt(self.clock.raw(), "user_barge_in")
                self._check_receipts()
            if ev.committed:
                self._inputs.pop(ev.item_id, None)
            self._emit(InputTranscribed(self.clock.now(), item_id=ev.item_id, text=ev.text, final=ev.final,
                                        start_ms=ev.start_ms, end_ms=ev.end_ms, committed=ev.committed,
                                        extra={**ev.extra, **self._input_voices(ev.start_ms, ev.end_ms)}))
        elif isinstance(ev, InputCommitted):
            self._inputs.pop(ev.item_id, None)
            self._emit(InputReceived(self.clock.now(), item_id=ev.item_id, start_ms=ev.start_ms, end_ms=ev.end_ms,
                                     extra={**ev.extra, **self._input_voices(ev.start_ms, ev.end_ms)}))
        elif isinstance(ev, ClockAnchor):
            if self.receipts and ev.name == "session_updated":
                self.receipts.anchor = ev.t - self.clock.t0
                self._check_receipts()
            # the moment on the trial clock, whenever the event is delivered
            self._emit(Diagnostic(self.clock.now(), owner=self.info.protocol, name="anchor", data={
                "anchor": ev.name, "anchor_t": round(self.clock.raw() - (time.monotonic() - ev.t), 6)}))
        elif isinstance(ev, UsageUpdate):
            self._emit(Diagnostic(self.clock.now(), owner=self.info.protocol, name="usage",
                                  data={"usage": ev.usage.raw}))
        elif isinstance(ev, ResponseDone):
            await self._response_done(ev)
        elif isinstance(ev, ProviderError):
            if self.settings.provider_errors == "retry":
                self._emit(ProviderErrorSeen(self.clock.now(), data=ev.data))
                self._fail(self._provider_failure(ev.failure))
                return
            self._emit(ProviderErrorSeen(self.clock.now(), data=ev.data, error=ev.error))
            if ev.failure is not None:
                self._fail(ev.failure)
            elif ev.refused == "response" and self._requested:
                self._requested = False
            elif ev.refused == "tool_result":
                # the result never reached the model: no response is due for it, and none was accepted
                self._results_pending.discard(ev.data.get("call_id"))
                if not self._results_pending:
                    self._continuation_pending = False
                self._requested = False
        elif isinstance(ev, ToolResultAcknowledged):
            await self._maybe_request()
        elif isinstance(ev, Notice):
            self._emit(Diagnostic(self.clock.now(), owner=self.info.protocol, name=ev.name, data=ev.data))
        elif isinstance(ev, SessionClosed):
            self._fail(SessionError(f"the session closed before the trial ended ({ev.reason})", "infra"))

    def _speech_complete(self, ev: OutputTranscript) -> None:
        item = self._items.get(ev.item_id)
        speech = AgentSpeech(self.clock.now(), item_id=ev.item_id, response_id=ev.response_id,
                             seq=self._response_seq(ev.response_id), text=ev.text, status=ev.status,
                             duration_s=round((item.samples if item else 0) / self.rate, 3))
        if not ev.text:
            return
        if ev.item_id in self.player.started:
            self._emit(AgentSpeech(**{**speech.__dict__, "audio_start_t": self.player.started[ev.item_id]}))
        elif self.player.queued(ev.item_id):
            self._pending_speech[ev.item_id] = speech  # reported when its playback starts
        else:
            self._emit(speech)  # dropped before it played: never heard

    @staticmethod
    def _provider_failure(failure: SessionError | None) -> SessionError:
        if failure is not None and failure.kind in ("client", "quota", "rate_limit", "infra"):
            return failure
        return SessionError("provider failed during response", "infra", where="response")

    async def _response_done(self, ev: ResponseDone) -> None:
        if self.settings.provider_errors == "retry" and (
                ev.status == "failed" or (ev.status == "incomplete" and ev.response_id not in self._muted)):
            ev = replace(ev, failure=self._provider_failure(ev.failure))
        response = self._responses.setdefault(ev.response_id, _Response(self.latest_seq(), self.clock.raw()))
        self.n_responses = len(self._responses)
        if isinstance(self.player, ElapsedPlayer):
            if ev.status == "completed":
                self.player.mark_done(i for i, item in self._items.items() if item.response_id == ev.response_id)
            else:
                self._muted.add(ev.response_id)
                self.player.cancel(self.clock.raw(), ev.response_id, ev.status)
            self._awaiting_idle.add(ev.response_id)
        elif self.output is None:
            self.player.mark_done(ev.output_items)
        if ev.usage is not None and ev.usage.cost is not None:
            self.total_cost = (self.total_cost or 0.0) + ev.usage.cost
        if self._active == ev.response_id:
            self._active = None
        self._open.discard(ev.response_id)
        status = self.output.response_status(ev) if self.output is not None else ev.status
        extra = ev.extra
        if isinstance(self.player, ElapsedPlayer):
            extra = {**extra, "stage": "tool_wait" if response.calls else "idle"}
        self._emit(ResponseEnded(
            self.clock.now(), response_id=ev.response_id, seq=response.seq, status=status, details=ev.details,
            usage=ev.usage, total_cost=self.total_cost, n_tool_calls=response.calls,
            latency_s=round(self.clock.raw() - response.started_raw, 3), error=ev.error, failure=ev.failure,
            extra=extra))
        if self.output is not None:
            self.output.response_ended(ev, status)
        if ev.failure is not None:
            self._fail(ev.failure)
            return
        await self._maybe_request()

    # ------------------------------------------------------------------ tool results and the response gate
    async def tool_result(self, result: ToolResult, observation: Observation | None = None, *,
                          respond: bool = True) -> ToolDelivery:
        pending = self._continuation_pending
        delivery = await self.session.tool_result(result, observation)
        self._calls_open = max(0, self._calls_open - 1)
        if delivery == "superseded":
            respond = False  # the server had already rejected the result: nothing to continue from
        elif respond:
            self._results_pending.add(result.call_id)
        if not (self.info.continuation == "auto" and self.info.policy.quiet_after_tool_result):
            self._continuation_pending = True if respond else pending
        await self._maybe_request()
        return delivery

    async def _maybe_request(self) -> None:
        if self._held or self._failed or self.info.continuation != "explicit":
            return
        if self.gate.should_request(self.activity()) and self.session.accepts_response_request():
            self._continuation_pending, self._requested = False, True
            await self.session.request_response()
