"""Output of a session that sends one continuous audio stream (``output_items="stream"``).

The stream has no responses and no items, and it carries silence between the agent's sentences. The strategy
finds the *voice runs* in it: a run opens with a packet whose peak reaches ``voice_peak_min`` and stays open
while voiced packets keep arriving within ``voice_gap_s`` and its audio is still playing. Packets of an open
run are played, silence included; packets outside a run are dropped and counted. Every run is reported as a
response of kind ``voice`` with one playback item, played on the wall clock until it is exhausted.

The transcript of the stream arrives as fragments with positions in the stream. When the trial is over each
fragment is given to the run that was playing at its position (moved by ``transcript_lead_ms``, the time the
transcript runs ahead of the audio), and every run that played is reported with its text: ``agent_speech`` and
``agent_speech_played``, both at the time its playback ended.

The session provides the parameters in ``output_options``: ``voice_peak_min`` (0..1), ``voice_gap_s``,
``transcript_lead_ms`` and ``response_prefix`` (voice runs are named ``<prefix>/<n>``, their items
``<prefix>/<n>/pcm``).
"""
from __future__ import annotations

import time
from typing import Any, Mapping, Sequence

import numpy as np

from duplexcua.api import AgentEvent, AudioOut, OutputTranscript
from duplexcua.audio.player import EndReason, OnsetPlayer, PlayItem
from duplexcua.runner.events import (AgentSpeech, AgentSpeechPlayed, Diagnostic, PlaybackEnded, PlaybackStarted,
                                     VoiceAudio)

from . import OutputHost, OutputStrategy, SpeechSpan

DEFAULTS = {"voice_peak_min": 0.02, "voice_gap_s": 0.5, "transcript_lead_ms": 0, "response_prefix": "voice"}
ITEM_SUFFIX = "/pcm"
FULL_SCALE = 32768
PEAK_DECIMALS = 5
TEXT_EVIDENCE = "output_stream_lead_in_played_samples"


def peak_of(pcm: bytes) -> float:
    """The largest sample magnitude of PCM16 audio, as a fraction of full scale."""
    samples = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype="<i2")
    if not samples.size:
        return 0.0
    return round(int(np.abs(samples.astype(np.int32)).max()) / FULL_SCALE, PEAK_DECIMALS)


class StreamOutput(OutputStrategy):
    """Voice runs, playback and speech records of a continuous output stream (module docstring)."""

    def __init__(self, host: OutputHost):
        super().__init__(host)
        options: Mapping[str, Any] = {**DEFAULTS, **getattr(host.session, "output_options", {})}
        self.peak_min, self.gap_s = options["voice_peak_min"], options["voice_gap_s"]
        self.lead_ms, self.prefix = options["transcript_lead_ms"], options["response_prefix"]
        self.player = OnsetPlayer(host.rate, self._started, self._ended, self._dropped)
        self.unvoiced_frames = self.unvoiced_samples = 0  # audio outside any voice run
        self._run: str | None = None  # response id of the newest voice run
        self._item: str | None = None  # its current playback item
        self._segment = 1
        self._runs = 0
        self._last_voice_t: float | None = None
        self._finished: list[tuple[PlayItem, float, EndReason]] = []
        self._items: dict[str, PlayItem] = {}
        self._fragments: list[OutputTranscript] = []

    # ------------------------------------------------------------------ session events
    async def on_event(self, ev: AgentEvent) -> bool:
        if isinstance(ev, AudioOut):
            self._audio(ev)
            return True
        if isinstance(ev, OutputTranscript):
            if ev.start_ms is not None:
                self._fragments.append(ev)
            return True
        return False

    def _run_open(self, now: float) -> bool:
        self.player.advance_playing(now)
        return (self._run is not None and now - self._last_voice_t <= self.gap_s
                and any(item.response_id == self._run for item in self.player.queue))

    def _audio(self, ev: AudioOut) -> None:
        n = len(ev.pcm) // 2
        voiced = bool(n) and peak_of(ev.pcm) >= self.peak_min
        if voiced:
            arrived = self.host.clock.raw() - (time.monotonic() - ev.t)
            if not self._run_open(arrived):
                self._runs += 1
                self._run = f"{self.prefix}/{self._runs}"
                self._item, self._segment = self._run + ITEM_SUFFIX, 1
                self.host.begin_response(self._run, kind="voice", t=arrived)
            self._last_voice_t = arrived
        now = self._last_voice_t if voiced else self.host.clock.raw()
        if not voiced and not self._run_open(now):
            self.unvoiced_frames += 1
            self.unvoiced_samples += n
            return
        if not n:
            return
        self.player.advance_playing(now)  # settle the old buffer before crediting the new samples
        if self.player.exhausted(self._item):
            self._segment += 1
            self._item = f"{self._run}{ITEM_SUFFIX}/{self._segment}"
        item = self.player.feed(self._item, self._run, self.host.response_seq(self._run), n)
        self._items[item.item_id] = item
        stream_ms = ev.stream_ms or 0
        if item.stream_start_ms is None:
            item.stream_start_ms = item.voiced_stream_end_ms = stream_ms
        if voiced:
            item.voiced_stream_end_ms = stream_ms + n * 1000 / self.host.rate
        self.host.emit(VoiceAudio(self.host.clock.now()))

    # ------------------------------------------------------------------ playback
    def _started(self, item: PlayItem) -> None:
        self.host.emit(PlaybackStarted(round(item.onset, 3), item_id=item.item_id, response_id=item.response_id,
                                       seq=item.seq))

    def _ended(self, item: PlayItem, reason: EndReason, cause: str | None) -> None:
        rate = self.host.rate
        self.host.emit(PlaybackEnded(
            round(item.end_t, 3), item_id=item.item_id, response_id=item.response_id, seq=item.seq, reason=reason,
            cause=cause, start_t=item.start_t, played_ms=item.played_ms(rate), received_ms=item.received_ms(rate),
            end_t=item.end_t, extra={"cut_source": item.cut_source}))
        self._finished.append((item, item.end_t, reason))
        self.host.end_response(item.response_id, status="completed" if reason == "finished" else "cancelled",
                               t=item.end_t, kind="voice")

    def _dropped(self, item: PlayItem, now: float, cause: str) -> None:
        self.host.emit(Diagnostic(round(now, 3), name="audio_item_dropped", data={
            "item_id": item.item_id, "response_id": item.response_id, "cause": cause,
            "cut_source": item.cut_source}))

    def speech_spans(self, now: float) -> Sequence[SpeechSpan]:
        self.player.advance_playing(now)
        spans = [SpeechSpan(item.seq, item.start_t, end) for item, end, _ in self._finished]
        spans += [SpeechSpan(item.seq, item.start_t, item.onset + item.played / self.host.rate)
                  for item in self.player.queue if item.start_t is not None]
        return spans

    # ------------------------------------------------------------------ the end of the trial
    def freeze(self, now: float) -> None:
        self.player.stop(now)
        self._report_speech()

    def _owner(self, position_ms: float, ordered: list[PlayItem]) -> PlayItem | None:
        """The item a transcript fragment at ``position_ms`` belongs to: the one whose voiced audio covers the
        position, else the next one that starts within the voice gap."""
        for item in ordered:
            if item.stream_start_ms <= position_ms < item.voiced_stream_end_ms:
                return item
        return next((item for item in ordered if 0 <= item.stream_start_ms - position_ms <= self.gap_s * 1000), None)

    def _report_speech(self) -> None:
        rate = self.host.rate
        texts = {item.item_id: "" for item, _, _ in self._finished}
        ordered = sorted(self._items.values(), key=lambda item: item.stream_start_ms)
        for fragment in self._fragments:
            position = fragment.start_ms + self.lead_ms
            owner = self._owner(position, ordered)
            # Nothing is credited to an item that did not play; a fragment placed before its item's start counts
            # from the item's start.
            if (owner is not None and owner.item_id in texts and owner.played > 0
                    and max(position, owner.stream_start_ms) < owner.stream_start_ms + owner.played * 1000 / rate):
                texts[owner.item_id] += fragment.text
        for item, end, reason in self._finished:
            text, t = texts[item.item_id], round(end, 3)
            self.host.emit(AgentSpeech(
                t, item_id=item.item_id, response_id=item.response_id, seq=item.seq, text=text,
                status="completed" if reason == "finished" else "incomplete",
                duration_s=round(item.received / rate, 3), audio_start_t=item.start_t))
            self.host.emit(AgentSpeechPlayed(
                t, item_id=item.item_id, response_id=item.response_id, seq=item.seq, played_text=text,
                played_ms=item.played_ms(rate),
                extra={"text_evidence": TEXT_EVIDENCE, "output_stream_start_ms": item.stream_start_ms}))
        self._finished.clear()
        self._items.clear()


def create(host: OutputHost) -> StreamOutput:
    return StreamOutput(host)
