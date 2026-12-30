"""Segment continuous and per-response PCM for elapsed-time playback."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable

import numpy as np

from duplexcua.api import AgentEvent, AudioOut, OutputInterrupted, OutputTranscript, ResponseDone
from duplexcua.audio.player import ElapsedPlayer, PlayItem


@dataclass
class Run:
    item: str
    start_ms: float
    voiced_end_ms: float
    last_voice: float


class StreamRuns:
    """The stream clock advances through silence. Only active voice runs enter the player."""

    def __init__(self, player: ElapsedPlayer, start: Callable[[str], None], *, gap_clock: str):
        self.player, self.start = player, start
        self.wall_gap = gap_clock == "wall"
        self.samples = 0
        self.runs: dict[str, Run] = {}
        self.current: Run | None = None
        self.fragments: list[OutputTranscript] = []

    def tick(self, now: float) -> None:
        run = self.current
        if run and now - run.last_voice > .5:
            # A long packet may still be audible when the silence timer expires.
            self.player.advance(now)
            if any(i.item_id == run.item and i.played >= i.received for i in self.player.queue):
                self.player.mark_done([run.item])
                self.current = None

    def prepare(self, event: AgentEvent, now: float) -> AgentEvent | None:
        if isinstance(event, OutputTranscript):
            if event.start_ms is not None and event.end_ms is not None:
                self.fragments.append(event)
            return None
        if not isinstance(event, AudioOut):
            return event
        start = self.samples * 1000 / self.player.rate
        pcm = np.frombuffer(event.pcm, dtype="<i2")
        self.samples += pcm.size
        voiced = bool(pcm.size and np.max(np.abs(pcm.astype(np.int32))) >= .02 * 32768)
        run = self.current
        if run and self.wall_gap and now - run.last_voice > .5:
            if not voiced:
                return None
            self.player.mark_done([run.item])
            self.player.advance(now)
            self.player.cancel(now, run.item, "new_output")
            run = None
        if run and not self.wall_gap and start > run.voiced_end_ms + 500:
            self.player.mark_done([run.item])
            self.current = run = None
        if run is None:
            if not voiced:
                return None
            item = f"voice/{len(self.runs) + 1}"
            self.current = self.runs[item] = run = Run(item, start, start, now)
            self.start(item)
        if voiced:
            run.last_voice = now
            run.voiced_end_ms = self.samples * 1000 / self.player.rate
        return replace(event, item_id=run.item, response_id=run.item)

    def ended(self, item: PlayItem) -> str:
        """Attribute only transcript fragments heard before the cut."""
        run = self.runs[item.item_id]
        if self.current is run:
            self.current = None
        played = item.played * 1000 / self.player.rate
        text = []
        remaining = []
        for part in self.fragments:
            pos = part.start_ms
            if self.wall_gap:
                pos += 900
                if run.start_ms - 500 <= pos < run.voiced_end_ms and max(pos, run.start_ms) < run.start_ms + played:
                    text.append(part.text)
                continue
            owner = next((r for r in self.runs.values() if r.start_ms <= pos < r.voiced_end_ms), None)
            if owner is None:
                owner = next((r for r in self.runs.values() if 0 <= r.start_ms - pos <= 500), None)
            if owner is not run:
                remaining.append(part)
            elif (part.end_ms <= run.start_ms + played if part.end_ms > pos else max(0, pos - run.start_ms) < played):
                text.append(part.text)
        if not self.wall_gap:
            self.fragments = remaining
        return "".join(text)


class ResponseSegments:
    """A new audio packet after an underrun starts a separate playback interval."""

    def __init__(self, player: ElapsedPlayer):
        self.player = player
        self.parts: dict[str, int] = {}
        self.text: dict[str, str] = {}
        self.snapshots: dict[str, str] = {}

    def prepare(self, event: AgentEvent, now: float) -> AgentEvent | None:
        if not isinstance(event, (AudioOut, OutputTranscript, ResponseDone)):
            return event
        rid = event.response_id
        if not rid:
            raise ValueError("response audio without a response ID")
        if isinstance(event, OutputTranscript):
            self.text[rid] = event.text if event.final else self.text.get(rid, "") + event.text
            return None
        self.player.advance(now)
        if isinstance(event, ResponseDone):
            if event.interrupted_if_buffered and any(i.response_id == rid for i in self.player.queue):
                return replace(event, status="cancelled")
            return event
        number = self.parts.get(rid, 1)
        key = f"{rid}/pcm/{number}"
        if any(i.item_id == key and i.played >= i.received for i in self.player.queue):
            self.player.mark_done([key])
            self.player.advance(now)
            number += 1
            key = f"{rid}/pcm/{number}"
        self.parts[rid] = number
        self.snapshots[key] = self.text.get(rid, "")
        return replace(event, item_id=key)

    def ended(self, item: PlayItem) -> str:
        return self.snapshots.pop(item.item_id, "")


class TurnSegments:
    """One playback item per model turn, for a protocol that marks only the end of a turn and cuts a turn
    itself (``per_response`` / ``response_done``). The item carries the turn's id; its text is the turn's
    transcript so far. When the server reports an interruption all playback stops, and what still arrives of
    the cut turn is not played."""

    def __init__(self, player: ElapsedPlayer):
        self.player = player
        self.text: dict[str, str] = {}
        self.cut: set[str] = set()

    def prepare(self, event: AgentEvent, now: float) -> AgentEvent | None:
        if isinstance(event, OutputInterrupted):
            if event.response_id:
                self.cut.add(event.response_id)
            for rid in dict.fromkeys(item.response_id for item in self.player.queue):
                self.player.cancel(now, rid, "interrupted")
            return None
        if not isinstance(event, (AudioOut, OutputTranscript)):
            return event
        rid = event.response_id
        if not rid:
            raise ValueError("turn output without a response ID")
        if isinstance(event, OutputTranscript):
            self.text[rid] = event.text if event.final else self.text.get(rid, "") + event.text
            return None
        return None if rid in self.cut else replace(event, item_id=rid)

    def ended(self, item: PlayItem) -> str:
        return self.text.get(item.response_id, "")
