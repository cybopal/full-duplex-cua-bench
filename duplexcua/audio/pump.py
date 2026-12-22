"""The audio pump: sends the user audio track to a session in real time."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable, Protocol

from .clips import pcm16
from .resample import resample
from .track import TimelineTrack


class Clock(Protocol):
    def raw(self) -> float: ...


@dataclass(frozen=True)
class ChunkSent:
    """One chunk of the track was sent: its index, its end on the trial clock, the utterances voiced in it and
    how late it was sent."""

    index: int
    end_s: float
    speech: tuple[str, ...]
    lag_s: float


class AudioPump:
    """Every ``chunk_s`` takes the next chunk of the track, resamples it to the session's rate, splits it into
    the session's frames and sends them.

    Pacing is absolute: chunk ``j`` is sent when its end time ``(j + 1) * chunk_s`` has passed on the trial
    clock, as a microphone delivers what it has captured. A late pump catches up; no audio is dropped. Between
    two sends at least ``min_gap_s`` passes.
    """

    def __init__(self, *, clock: Clock, track: TimelineTrack, send: Callable[[bytes], Awaitable[None]],
                 sample_rate: int, frame_ms: int, chunk_s: float, min_gap_s: float = 0.0,
                 on_chunk: Callable[[ChunkSent], Awaitable[None]] | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self.clock, self.track, self.send = clock, track, send
        self.sample_rate, self.chunk_s, self.min_gap_s = sample_rate, chunk_s, min_gap_s
        self.frame_bytes = 2 * sample_rate * frame_ms // 1000
        self.on_chunk, self.sleep = on_chunk, sleep
        self.sent_chunks = 0

    async def run(self) -> None:
        """Send chunks until cancelled."""
        j, last_send = 0, None
        while True:
            end_s = (j + 1) * self.chunk_s
            await self.sleep(max(0.0, end_s - self.clock.raw()))
            rate = self.track.sample_rate
            speech = self.track.voices_in(round(j * self.chunk_s * rate), round(end_s * rate))
            pcm = pcm16(resample(self.track.samples, rate, self.sample_rate,
                                 round(j * self.chunk_s * self.sample_rate), round(end_s * self.sample_rate)))
            for i in range(0, len(pcm), self.frame_bytes):
                if self.min_gap_s and last_send is not None:
                    await self.sleep(max(0.0, last_send + self.min_gap_s - self.clock.raw()))
                await self.send(pcm[i:i + self.frame_bytes])
                last_send = self.clock.raw()
            self.sent_chunks = j + 1
            if self.on_chunk:
                await self.on_chunk(ChunkSent(j, end_s, tuple(speech), self.clock.raw() - end_s))
            j += 1
