"""Output of a session that sends one continuous audio stream without ids, played run by run
(``output_items="stream"``, ``output_end="item_done"``).

The stream is cut into *voice runs*. A run opens with a packet whose peak reaches ``peak_min`` and takes every
packet that follows; it closes when no voiced packet has arrived for ``gap_s`` of trial time, or when the
stream position has moved more than ``gap_s`` past its last voiced sample. Audio outside a run (digital silence
between utterances) is not played. Each run is one response (``<prefix>/<n>``) with one playback item
(``<prefix>/<n>/pcm``); it plays like a server item whose end is the run's close: an underrun stalls playback,
and the item ends once it is closed and played out.

The transcript arrives as fragments with positions in the output stream. When the trial is over each fragment
goes to the run whose voiced span holds its position (or that starts within ``gap_s`` after it) if playback had
reached it, and every run that played is reported as one ``agent_speech`` with the text heard, and one
``agent_speech_played``.

The session's ``stream_options`` mapping may set ``gap_s``, ``peak_min``, ``transcript_lead_ms`` (how far the
audio of a fragment trails its position) and ``response_prefix``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np

from duplexcua.api import AgentEvent, AudioOut, OutputTranscript
from duplexcua.audio.player import BudgetPlayer, EndReason, PlayItem
from duplexcua.runner.events import (AgentSpeech, AgentSpeechPlayed, Diagnostic, PlaybackEnded, PlaybackStarted,
                                     VoiceAudio)

from . import OutputHost, OutputStrategy, SpeechSpan

DEFAULTS = {"gap_s": 0.5, "peak_min": 0.02, "transcript_lead_ms": 0, "response_prefix": "voice"}
ITEM_SUFFIX = "/pcm"
PCM_SCALE = 32768
TEXT_EVIDENCE = "output_stream_lead_in_played_samples"
END_CAUSE = "episode_end"


@dataclass
class _Run:
    """One voice run: its play item, where it starts in the stream and where its voiced audio ends (ms)."""

    item: PlayItem
    stream_start: float
    voiced_end: float = 0.0
    text: str = ""


@dataclass
class _Ended:
    run: _Run
    end_t: float
    reason: EndReason


@dataclass
class _Fragment:
    text: str
    start_ms: float
    end_ms: float = field(default=0.0)


class _RunPlayer(BudgetPlayer):
    """A budget player whose clock runs only while an item plays: the time before an item starts is not owed
    to it."""

    def advance(self, now: float) -> None:
        if not self.queue or self.queue[0].start_t is None:
            self._last = now
        super().advance(now)

    @property
    def last(self) -> float | None:
        """The trial time of the last advance."""
        return self._last


class VoiceRuns(OutputStrategy):
    """Playback, responses and speech records of voice runs (module docstring)."""

    def __init__(self, host: OutputHost):
        super().__init__(host)
        options: Mapping[str, Any] = {**DEFAULTS, **getattr(host.session, "stream_options", {})}
        self.gap_s, self.peak_min = options["gap_s"], options["peak_min"]
        self.lead_ms, self.prefix = options["transcript_lead_ms"], options["response_prefix"]
        self.player = _RunPlayer(host.rate, self._started, self._ended)
        self._runs: dict[str, _Run] = {}  # by item id
        self._open: _Run | None = None
        self._last_voiced: float | None = None  # trial time of the last voiced packet
        self._n_runs = self._stream_samples = 0
        self._ended_runs: list[_Ended] = []
        self._fragments: list[_Fragment] = []
        self.unvoiced_samples = 0

    # ------------------------------------------------------------------ session events
    async def on_event(self, ev: AgentEvent) -> bool:
        if isinstance(ev, AudioOut):
            self._packet(ev, self.host.clock.raw())
            return True
        if isinstance(ev, OutputTranscript):
            self._fragments.append(_Fragment(ev.text, ev.start_ms or 0, ev.end_ms if ev.end_ms is not None
                                             else (ev.start_ms or 0)))
            return True
        return False

    def _close(self) -> None:
        if self._open is not None:
            self.player.mark_done({self._open.item.item_id})
            self._open = None

    def _advance(self, now: float) -> None:
        if self._open is not None and now > self._last_voiced + self.gap_s:
            self._close()
        self.player.advance(now)

    def _advance_playing(self, now: float) -> None:
        if self.player.queue and self.player.queue[0].start_t is not None:
            self._advance(now)

    def _packet(self, ev: AudioOut, now: float) -> None:
        samples = np.frombuffer(ev.pcm, dtype="<i2")
        n, position = samples.size, self._stream_samples * 1000 / self.host.rate
        self._stream_samples += n
        voiced = bool(n) and float(np.max(np.abs(samples.astype(float) / PCM_SCALE))) >= self.peak_min
        self._advance_playing(now)
        if self._open is not None and position > self._open.voiced_end + self.gap_s * 1000:
            self._close()
        if self._open is None:
            if not voiced:
                self.unvoiced_samples += n
                return
            self._n_runs += 1
            response_id = f"{self.prefix}/{self._n_runs}"
            seq = self.host.begin_response(response_id, kind="voice", t=now)
            self.player.feed(response_id + ITEM_SUFFIX, response_id, seq, n)
            self._open = self._runs[response_id + ITEM_SUFFIX] = _Run(self.player.queue[-1], position)
        else:
            self._open.item.received += n
        if voiced:
            self._last_voiced = now
            self._open.voiced_end = position + n * 1000 / self.host.rate
        self.host.emit(VoiceAudio(self.host.clock.now()))

    # ------------------------------------------------------------------ playback
    def tick(self, now: float) -> None:
        self._advance(now)

    def _started(self, item: PlayItem) -> None:
        self.host.emit(PlaybackStarted(self.host.clock.now(), item_id=item.item_id, response_id=item.response_id,
                                       seq=item.seq))

    def _ended(self, item: PlayItem, reason: EndReason, cause: str | None) -> None:
        self.host.emit(PlaybackEnded(
            self.host.clock.now(), item_id=item.item_id, response_id=item.response_id, seq=item.seq, reason=reason,
            cause=cause, start_t=item.start_t, played_ms=item.played_ms(self.host.rate),
            received_ms=item.received_ms(self.host.rate)))
        end_t = self.player.last
        self._ended_runs.append(_Ended(self._runs[item.item_id], end_t, reason))
        self.host.end_response(item.response_id, status="completed" if reason == "finished" else "cancelled",
                               t=end_t, kind="voice")

    def speech_spans(self, now: float) -> Sequence[SpeechSpan]:
        self._advance_playing(now)
        spans = [SpeechSpan(e.run.item.seq, e.run.item.start_t, e.end_t) for e in self._ended_runs]
        spans += [SpeechSpan(item.seq, item.start_t, item.start_t + item.played / self.host.rate)
                  for item in self.player.queue if item.start_t is not None]
        return spans

    # ------------------------------------------------------------------ the end of the trial
    def freeze(self, now: float) -> None:
        self._close()
        self._advance_playing(now)
        for item in self.player.queue:
            if item.start_t is None:
                self.host.emit(Diagnostic(round(now, 3), name="audio_item_dropped", data={
                    "item_id": item.item_id, "response_id": item.response_id, "cause": END_CAUSE}))
                self.host.end_response(item.response_id, status="cancelled", t=now, kind="voice")
            else:
                self._ended(item, "episode_end", None)
        self.player.queue.clear()
        self._report_speech()

    def _report_speech(self) -> None:
        """Attribute the transcript fragments to the runs that played, and report each run's speech."""
        rate, runs = self.host.rate, [e.run for e in self._ended_runs]
        for fragment in self._fragments:
            position = fragment.start_ms + self.lead_ms
            owner = next((r for r in runs if r.stream_start <= position < r.voiced_end), None)
            if owner is None:
                owner = next((r for r in runs if 0 <= r.stream_start - position <= self.gap_s * 1000), None)
            if owner is None or owner.item.played <= 0:
                continue
            played_ms = owner.item.played * 1000 / rate
            if fragment.end_ms > fragment.start_ms:
                heard = max(position, fragment.end_ms + self.lead_ms) <= owner.stream_start + played_ms
            else:
                heard = max(0, position - owner.stream_start) < played_ms
            if heard:
                owner.text += fragment.text
        self._fragments.clear()
        for ended in self._ended_runs:
            run, item = ended.run, ended.run.item
            self.host.emit(AgentSpeech(
                round(ended.end_t, 3), item_id=item.item_id, response_id=item.response_id, seq=item.seq, text=run.text,
                status="completed" if ended.reason == "finished" else "incomplete",
                duration_s=round(item.received / rate, 3), audio_start_t=item.start_t))
            self.host.emit(AgentSpeechPlayed(
                round(ended.end_t, 3), item_id=item.item_id, response_id=item.response_id, seq=item.seq,
                played_text=run.text, played_ms=int(item.played * 1000 / rate),
                extra={"output_stream_start_ms": run.stream_start, "text_evidence": TEXT_EVIDENCE}))
        self._ended_runs.clear()


def create(host: OutputHost) -> VoiceRuns:
    return VoiceRuns(host)
