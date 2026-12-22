"""Match provider transcript spans against queued speech on the appropriate clock."""
from __future__ import annotations

from dataclasses import dataclass

from duplexcua.api import InputTranscript

from .queue import Delivery


@dataclass
class Segment:
    item: str
    start: float
    end: float
    text: str
    last: float
    owners: tuple[str, ...] | None = None


class TranscriptReceipts:
    """Keep transcript evidence even when it arrives before the final chunk's send completes."""

    def __init__(self, rule: str, deliveries: dict[str, Delivery]):
        if rule not in ("delta", "anchored", "lagged"):
            raise ValueError(f"unknown transcript rule {rule!r}")
        self.rule, self.deliveries = rule, deliveries
        self.segments: list[Segment] = []
        self.current: Segment | None = None
        self.starts: dict[str, float] = {}
        self.anchor: float | None = None
        self.sent_ms = 0.0

    def _owners(self, run: Segment) -> tuple[str, ...]:
        if run.owners is not None:
            return run.owners
        foreground = [d for d in self.deliveries.values() if d.role != "background"
                      and d.stream_start_ms is not None and d.stream_end_ms is not None]
        if self.rule == "anchored":
            if self.anchor is None:
                return ()
            start, end = self.anchor + run.start / 1000, self.anchor + run.end / 1000
            return tuple(d.utt_id for d in foreground if d.sent and max(start, d.voice_start) < min(end, d.media_end))
        lag = 850 if self.rule == "lagged" else 0
        owners = tuple(d.utt_id for d in foreground
                       if max(run.start - lag, d.stream_start_ms) < min(run.end - lag, d.stream_end_ms))
        if owners or self.rule != "delta":
            return owners
        # A trailing clock can identify a single clip, but never choose between two candidates.
        late = [d.utt_id for d in foreground if run.start >= d.stream_start_ms and run.end <= d.stream_end_ms + 1500]
        return tuple(late) if len(late) == 1 else ()

    def _close(self) -> None:
        if self.current and self.rule == "delta":
            self.current.owners = self._owners(self.current)
        self.current = None

    def advance(self, now: float) -> bool:
        """Close a transcript run on its silence boundary and request a delivery check."""
        run = self.current
        if run is None or now - run.last <= (1 if self.rule == "delta" else .5):
            return False
        owners = self._owners(run)
        if self.rule == "delta" and owners and not any(self.deliveries[k].sent for k in owners):
            return False
        self._close()
        return True

    def append(self, event: InputTranscript, now: float) -> bool:
        """Return whether the first input delta should cut current playback."""
        if self.rule == "lagged":
            if not event.item_id:
                return False
            if not event.final:
                self.starts[event.item_id] = self.sent_ms
            elif event.item_id in self.starts:
                self.segments.append(Segment(event.item_id, self.starts.pop(event.item_id), self.sent_ms,
                                             event.text, now))
            return False
        start, end = event.start_ms, event.end_ms
        if start is None or end is None:
            return False
        run = self.current
        cut = self.rule == "delta" and run is None
        if run is not None and ((self.rule == "delta" and (now - run.last > 1 or start - run.end > 1000))
                                or (self.rule == "anchored" and (now - run.last > .5 or run.start != start))):
            self._close()
        if self.current is None:
            prefix = "live_segment_" if self.rule == "delta" else "qwen_segment/"
            self.current = Segment(prefix + str(len(self.segments) + 1), start, end, "", now)
            self.segments.append(self.current)
        self.current.text += event.text
        self.current.end, self.current.last = end, now
        return cut

    def evidence(self, delivery: Delivery, *, allow_open: bool) -> dict | None:
        """Require coverage through the last voiced sample, including any lag correction for ownership."""
        if delivery.stream_end_ms is None or not delivery.sent:
            return None
        for run in reversed(self.segments):
            if not allow_open and self.rule == "delta" and run is self.current:
                continue
            if delivery.utt_id not in self._owners(run):
                continue
            if self.rule == "anchored":
                if self.anchor + run.end / 1000 + 1e-6 < delivery.voice_end:
                    continue
            elif run.end < delivery.stream_end_ms:
                continue
            delivery.vad_items = [run.item]
            delivery.stop_ms = delivery.stream_end_ms
            if self.rule == "delta":
                return dict(start_ms=run.start, end_ms=run.end, transcript=run.text, basis="input_transcript_delta_run")
            return {}
        return None
