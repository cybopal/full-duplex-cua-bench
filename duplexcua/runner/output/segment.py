"""Output of a session that cuts spoken responses out of a silent-padded stream
(``output_items="per_response"``, ``output_end="item_done"``).

Each response has one audio item. The session closes an item some time after its audio stopped (a silence
hangover), so playback keeps its own account of when samples were last played: an item that finished is
reported with the time of its last played sample, not the time its end was noticed.

Speech is reported once the session says an item's transcript is settled (a final
:class:`~duplexcua.api.OutputTranscript`; non-final ones carry the item's whole text so far):
``agent_speech`` at the item's playback start, when it started; when it is still queued, at the moment it
starts; as unplayed otherwise. Its duration is fixed when the item closes: the longer of the audio received
and the time from its playback start to its last played (or still buffered) sample. When the trial ends, the
response still open is closed and every transcript is reported as it stands.
"""
from __future__ import annotations

from dataclasses import dataclass

from duplexcua.api import AgentEvent, AudioEnd, AudioOut, OutputTranscript
from duplexcua.audio.player import EndReason, PlayItem, TrackingBudgetPlayer
from duplexcua.runner.events import AgentSpeech, PlaybackEnded, PlaybackStarted

from . import OutputHost, OutputStrategy, SpeechSpan

SPEECH_STATUS = "completed"


@dataclass
class _Speech:
    """One spoken response. ``duration_s`` is set when it closes; ``settled`` when its transcript is final;
    ``pending`` while it is closed, queued and waiting to start playing."""

    item_id: str
    response_id: str | None
    seq: int | None
    text: str = ""
    samples: int = 0
    duration_s: float = 0.0
    closed: bool = False
    settled: bool = False
    pending: bool = False


class SegmentedSpeech(OutputStrategy):
    """Playback and speech records of silence-delimited responses (module docstring)."""

    def __init__(self, host: OutputHost):
        super().__init__(host)
        self.player = TrackingBudgetPlayer(host.rate, self._started, self._ended)
        self._speech: dict[str, _Speech] = {}  # item id -> speech, in the order the items appeared

    # ------------------------------------------------------------------ session events
    async def on_event(self, ev: AgentEvent) -> bool:
        if isinstance(ev, AudioOut):
            speech = self._of(ev.item_id, ev.response_id)
            n = len(ev.pcm) // 2
            speech.samples += n
            self.player.feed(speech.item_id, speech.response_id, speech.seq, n)
        elif isinstance(ev, AudioEnd):
            self._close(self._of(ev.item_id, ev.response_id))
        elif isinstance(ev, OutputTranscript):
            speech = self._of(ev.item_id, ev.response_id)
            speech.text = ev.text
            if ev.final:
                self._settle(speech)
        else:
            return False
        return True

    def _of(self, item_id: str, response_id: str | None) -> _Speech:
        if item_id not in self._speech:
            self._speech[item_id] = _Speech(item_id, response_id, self.host.response_seq(response_id))
        return self._speech[item_id]

    def _duration(self, speech: _Speech) -> float:
        start_t = self.player.started.get(speech.item_id)
        end_t = self.player.item_end_t(speech.item_id)
        span = end_t - start_t if end_t is not None else 0.0
        return round(max(speech.samples / self.host.rate, span), 3)

    def _close(self, speech: _Speech) -> None:
        """No more audio comes for the item."""
        if speech.closed:
            return
        self.player.mark_done({speech.item_id})
        speech.closed = True
        speech.duration_s = self._duration(speech)
        speech.pending = speech.item_id not in self.player.started and self.player.queued(speech.item_id)

    def _settle(self, speech: _Speech) -> None:
        """The item's transcript is final: report its speech, now or when its playback starts."""
        speech.settled = True
        if not speech.text:
            speech.pending = False
        elif speech.item_id in self.player.started:
            self._report(speech, self.player.started[speech.item_id])
        elif not speech.pending:
            self._report(speech, None)

    def _report(self, speech: _Speech, start_t: float | None) -> None:
        self.host.emit(AgentSpeech(
            self.host.clock.now() if start_t is None else start_t, item_id=speech.item_id,
            response_id=speech.response_id, seq=speech.seq, text=speech.text, status=SPEECH_STATUS,
            duration_s=speech.duration_s, audio_start_t=start_t))

    # ------------------------------------------------------------------ playback
    def _started(self, item: PlayItem) -> None:
        self.host.emit(PlaybackStarted(self.host.clock.now(), item_id=item.item_id, response_id=item.response_id,
                                       seq=item.seq))
        speech = self._speech.get(item.item_id)
        if speech is not None and speech.pending:
            speech.pending = False
            if speech.settled:
                self._report(speech, item.start_t)

    def _ended(self, item: PlayItem, reason: EndReason, cause: str | None) -> None:
        rate = self.host.rate
        self.host.emit(PlaybackEnded(
            round(item.end_t, 3), item_id=item.item_id, response_id=item.response_id, seq=item.seq, reason=reason,
            cause=cause, start_t=item.start_t, played_ms=item.played_ms(rate), received_ms=item.received_ms(rate),
            end_t=round(item.end_t, 3)))

    def last_playback_t(self, now: float) -> float | None:
        return self.player.last_play_t

    def speech_spans(self, now: float) -> list[SpeechSpan]:
        """Every speech whose playback has started: a closed one with the duration fixed when it closed (one
        whose settled transcript is empty does not count), the open one with its duration so far."""
        spans = []
        for speech in self._speech.values():
            start_t = self.player.started.get(speech.item_id)
            if start_t is None or (speech.settled and not speech.text):
                continue
            duration = speech.duration_s if speech.closed else self._duration(speech)
            spans.append(SpeechSpan(speech.seq, start_t, start_t + duration))
        return spans

    def freeze(self, now: float) -> None:
        open_ = [s for s in self._speech.values() if not s.closed]
        for speech in open_:
            self._close(speech)
            self.host.end_response(speech.response_id, status=SPEECH_STATUS)
        for speech in self._speech.values():
            if not speech.settled:
                self._settle(speech)
        self.player.stop(now)
        for speech in self._speech.values():
            if speech.pending:
                speech.pending = False
                self._report(speech, None)


def create(host: OutputHost) -> SegmentedSpeech:
    return SegmentedSpeech(host)
