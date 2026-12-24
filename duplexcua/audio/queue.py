"""FIFO user audio and VAD receipts on the engine's 16 kHz sample clock."""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import numpy as np

from .clips import SAMPLE_RATE, UserClip


@dataclass
class Delivery:
    utt_id: str
    role: str
    pcm: bytes
    onset: int
    end: int
    pause: float
    offset: int = 0
    stream_start_ms: float | None = None
    voice_start: float | None = None
    stream_end_ms: float | None = None
    media_end: float = 0.0
    voice_end: float | None = None
    vad_items: list[str] = field(default_factory=list)
    active: set[str] = field(default_factory=set)
    stop_ms: float = -1.0
    sent: bool = False
    confirmed: bool = False
    before_start: Callable[[], Awaitable[bool]] | None = None

    def ready(self) -> bool:
        return self.sent and (self.role == "background" or (
            self.stream_end_ms is not None and not self.active and self.stop_ms >= self.stream_end_ms))


class QueueTrack:
    """One foreground voice and at most one quieter background voice. Keep PCM out of the host."""

    sample_rate = SAMPLE_RATE

    def __init__(self, *, guard_s=2.0, background_db=-10.0):
        self.guard_s, self.background_db = guard_s, background_db
        self.queue = deque()
        self.current = self.background = None
        self.deliveries = {}
        self.owners = {}
        self.opening = bytearray()
        self.pause_until = self.guard_until = 0.0
        self.suppressed = set()
        self.intervals = []

    def enqueue(self, clip: UserClip, role: str, pause: float, before_start=None):
        import audioop
        if len(clip.pieces) != 1 or clip.utt_id in self.deliveries:
            raise ValueError("expected one unique recording")
        piece, = clip.pieces
        pcm = np.rint(piece.samples * 32768).clip(-32768, 32767).astype("<i2").tobytes()
        delivery = Delivery(clip.utt_id, role, pcm, piece.onset, piece.end, pause)
        delivery.before_start = before_start
        if role == "background":
            source, target = audioop.rms(pcm, 2), audioop.rms(self.opening, 2)
            if self.background or not source or not target:
                raise ValueError("background audio needs a non-silent opening and an empty background track")
            delivery.pcm = audioop.mul(pcm, 2, target * 10 ** (self.background_db / 20) / source)
            voiced = np.flatnonzero(np.abs(np.frombuffer(delivery.pcm, "<i2").astype(int)) > 100)
            delivery.onset, delivery.end = (int(voiced[0]), int(voiced[-1]) + 1) if voiced.size else (0, 0)
            self.background = delivery
        else:
            if role == "opening":
                self.opening.extend(pcm)
            self.queue.append(delivery)
        self.deliveries[clip.utt_id] = delivery

    def vad_start(self, item):
        eligible = [d for d in self.deliveries.values() if not d.confirmed and not d.active
                    and d.role != "background" and (d is self.current or (
                        d.stream_end_ms is not None and (self.current is None or not d.sent)
                        and d.stream_end_ms > d.stop_ms))]
        if item and len(eligible) == 1:
            owner, = eligible
            self.owners[item] = owner
            owner.active.add(item)
            owner.vad_items.append(item)
            return owner.utt_id
        return None

    def vad_stop(self, item, ms):
        owner = self.owners.pop(item, None)
        if owner:
            owner.active.discard(item)
            if ms is not None:
                owner.stop_ms = max(owner.stop_ms, ms)
        return owner

    def voices_in(self, start, end):
        return list(dict.fromkeys(u for u, a, b in self.intervals if a < end and b > start))

    def take(self, now, size, busy, drop):
        import audioop
        while True:
            if self.current is None and self.queue and now >= self.pause_until:
                self.current = self.queue.popleft()
            d = self.current
            if not d or (d.role not in self.suppressed and not (d.role == "nudge" and busy)):
                break
            self.current = None
            drop(d)
        parts = []
        raw = bytes(size * 2)
        for d in (self.current, self.background):
            if not d:
                continue
            data = d.pcm[2 * d.offset:2 * (d.offset + size)]
            parts.append((d, len(data) // 2))
            raw = audioop.add(raw, data.ljust(size * 2, b"\0"), 2)
        return raw, parts

    async def next_block(self, now, size, busy, drop):
        while True:
            raw, parts = self.take(now(), size, busy(), drop)
            current = self.current
            if current is None or current.before_start is None:
                return raw, parts
            check, current.before_start = current.before_start, None
            if await check():
                return raw, parts
            self.current = None
            drop(current)

    def record(self, delivery, count, stream_ms, now):
        d = delivery
        start = max(now, d.media_end)
        d.media_end = start + count / SAMPLE_RATE
        lo = max(d.onset, d.offset) - d.offset
        hi = min(d.end - d.offset, count)
        first = d.voice_end is None
        if lo < hi:
            if first:
                d.stream_start_ms = stream_ms + lo / 16
                d.voice_start = start + lo / SAMPLE_RATE
            d.voice_end = start + hi / SAMPLE_RATE
            d.stream_end_ms = stream_ms + hi / 16
            self.intervals.append((d.utt_id, stream_ms * 16 + lo, stream_ms * 16 + hi))
        d.offset += count
        return lo < hi, first and lo < hi, start + lo / SAMPLE_RATE


class RelativePump:
    """Send one block immediately. Slow sends delay every subsequent block without catch-up."""

    def __init__(self, link):
        self.link, self.track = link, link.track
        self.audio = link.info.audio_in

    async def run(self):
        import audioop
        link, track = self.link, self.track
        tick = link.clock.raw()
        block = link.chunk_s
        frame_bytes = 2 * self.audio.sample_rate * self.audio.frame_ms // 1000
        sent_samples = 0
        state = last = None
        while True:
            raw, parts = await track.next_block(link.clock.raw, round(SAMPLE_RATE * block),
                                                lambda: link.activity().calls_open, link.drop_clip)
            if track.current is None or track.current.offset == 0:
                state = None
            if self.audio.sample_rate != SAMPLE_RATE:
                raw, state = audioop.ratecv(raw, 2, 1, SAMPLE_RATE, self.audio.sample_rate, state)
            started = link.clock.raw()
            for i in range(0, len(raw), frame_bytes):
                if last is not None and self.audio.min_gap_ms:
                    await asyncio.sleep(max(0, last + self.audio.frame_ms / 1000 - link.clock.raw()))
                last = link.clock.raw()
                frame = raw[i:i + frame_bytes]
                await link.session.send_audio(frame)
                if link.receipts is not None:
                    link.receipts.sent_ms = (sent_samples + (i + len(frame)) // 2) * 1000 / self.audio.sample_rate
            now = link.clock.raw()
            start_ms = sent_samples * 1000 / self.audio.sample_rate
            sent_samples += len(raw) // 2
            link.block_sent(parts, start_ms, sent_samples / self.audio.sample_rate, now)
            if track.background and track.background.offset * 2 == len(track.background.pcm):
                link.end_clip(track.background)
                track.background = None
                track.guard_until = now + track.guard_s
            tick = max(tick + block, started + block, now + (block if now - started >= block else 0))
            await asyncio.sleep(max(0, tick - link.clock.raw()))
            if track.current and track.current.offset * 2 == len(track.current.pcm):
                link.end_clip(track.current)
                track.pause_until = link.clock.raw() + track.current.pause
                track.current = None
