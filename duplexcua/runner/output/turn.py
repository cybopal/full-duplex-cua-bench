"""Output of a protocol that marks only the end of a model turn (``per_response`` / ``response_done``).

Audio of a turn plays in intervals (:class:`~duplexcua.audio.player.TurnPlayer`); the server may cut a turn
(:class:`~duplexcua.api.OutputInterrupted`), which stops all playback at once and mutes the rest of
that turn. Speech is reported per turn, once the turn has ended and none of its audio is left to play:

* ``agent_speech`` with the turn's transcript, dated at the start of its playback (``finalized_t`` says when
  it was written). A turn the trial's end caught is reported without text.
* ``agent_speech_played`` when a completed turn played to its end: only then is the whole transcript known to
  have been heard.
* speech whose audio never played is reported as unplayed.

A cut interval gets an ``audio_truncate`` diagnostic; for the first interval of a turn it carries the share of
the transcript received so far that corresponds to the samples played, as an estimate.
"""
from __future__ import annotations

from dataclasses import dataclass

from duplexcua.api import AgentEvent, AudioOut, OutputInterrupted, OutputTranscript, ResponseDone, ResponseStarted
from duplexcua.audio.player import EndReason, PlayItem, TurnPlayer
from duplexcua.runner.events import (AgentSpeech, AgentSpeechPlayed, Diagnostic, PlaybackEnded, PlaybackStarted)

from . import OutputHost, OutputStrategy

INTERRUPTED, EPISODE_END = "interrupted", "episode_end"
# Why a turn's speech is reported, by the status the turn ended with.
SEAL_REASONS = {"completed": "finished", "cancelled": INTERRUPTED}


@dataclass
class _Turn:
    """One model turn: its transcript and samples so far, whether the server cut it and how it ended."""

    seq: int | None
    text: str = ""
    samples: int = 0
    interrupted: bool = False
    end_status: str | None = None


class _Player(TurnPlayer):
    def mark_done(self, item_ids: object) -> None:
        """Items of this player end with their turn; an item-level end mark has no meaning."""


class TurnSpeech(OutputStrategy):
    """Playback and speech records of model turns (module docstring)."""

    def __init__(self, host: OutputHost):
        super().__init__(host)
        self.player = _Player(host.rate, host.tick_s, self._started, self._ended, self._dropped,
                              lambda rid: bool(self._turns[rid].end_status))
        self._turns: dict[str | None, _Turn] = {}
        self._active: str | None = None

    # ------------------------------------------------------------------ session events
    async def on_event(self, ev: AgentEvent) -> bool:
        if isinstance(ev, ResponseStarted):
            self._active = ev.response_id
            return False  # the link registers the response
        if isinstance(ev, OutputTranscript):
            if ev.response_id in self._turns or self._register(ev.response_id):
                self._turns[ev.response_id].text += ev.text
            return True
        if isinstance(ev, OutputInterrupted):
            if ev.response_id is not None and self._register(ev.response_id):
                self._turns[ev.response_id].interrupted = True
            self.player.cut(self.host.clock.raw(), INTERRUPTED)
            return True
        if isinstance(ev, AudioOut):
            self._register(ev.response_id)
            turn = self._turns[ev.response_id]
            n = len(ev.pcm) // 2
            turn.samples += n
            if n and not turn.interrupted:
                now = self.host.clock.raw()
                self.player.advance(now)  # an underrun cannot spend time from before this packet arrived
                self.player.feed(ev.response_id, turn.seq, n)
                self.player.advance(now)
            return True
        return False

    def _register(self, response_id: str | None) -> bool:
        if response_id not in self._turns:
            self._turns[response_id] = _Turn(self.host.response_seq(response_id))
        return True

    def response_ended(self, ev: ResponseDone, status: str) -> None:
        self._register(ev.response_id)
        if self._active == ev.response_id:
            self._active = None
        self._turn_ended(ev.response_id, status)

    def _turn_ended(self, response_id: str, status: str) -> None:
        turn = self._turns[response_id]
        turn.end_status = status
        if turn.samples:
            if not self.player.queued(response_id):
                self._speech(response_id, SEAL_REASONS.get(status, status))
        elif turn.text:
            self.host.emit(AgentSpeech(self.host.clock.now(), item_id=response_id, response_id=response_id,
                                       seq=turn.seq, text=turn.text, status=status, duration_s=0))

    # ------------------------------------------------------------------ playback
    def _started(self, item: PlayItem) -> None:
        self.host.emit(PlaybackStarted(item.onset, item_id=item.item_id, response_id=item.response_id,
                                       seq=item.seq))

    def _ended(self, item: PlayItem, reason: EndReason, cause: str | None) -> None:
        rate = self.host.rate
        self.host.emit(PlaybackEnded(item.end_t, item_id=item.item_id, response_id=item.response_id, seq=item.seq,
                                     reason=reason, cause=cause, start_t=item.start_t,
                                     played_ms=item.played_ms(rate), received_ms=item.received_ms(rate),
                                     end_t=item.end_t))
        turn = self._turns[item.response_id]
        if reason == INTERRUPTED:
            estimate = {}
            if self.player.intervals.get(item.response_id, 1) == 1:
                n = int(len(turn.text) * item.played / item.received)
                estimate["estimated_text_prefix"] = turn.text[:n]
            self.host.emit(Diagnostic(self.host.clock.now(), name="audio_truncate", data={
                "item_id": item.item_id, "cause": cause, **estimate, "audio_end_ms": item.played_ms(rate)}))
        if turn.end_status:
            self._speech(item.response_id, reason)

    def _dropped(self, item: PlayItem, cause: str) -> None:
        self.host.emit(Diagnostic(self.host.clock.now(), name="audio_item_dropped",
                                  data={"item_id": item.item_id, "cause": cause}))
        if self._turns[item.response_id].end_status:
            self._speech(item.response_id, cause)

    def _speech(self, response_id: str, reason: str) -> None:
        """Report the speech of a turn that has ended; ``reason`` is how its playback ended."""
        turn, rate, now = self._turns[response_id], self.host.rate, self.host.clock.now()
        duration = round(turn.samples / rate, 3)
        if response_id in self.player.started:
            start = self.player.started[response_id]
            if reason == "finished" and turn.end_status == "completed":
                self.host.emit(AgentSpeechPlayed(
                    now, item_id=response_id, response_id=response_id, seq=turn.seq, played_text=turn.text,
                    played_ms=turn.samples * 1000 // rate, extra={"duration": duration, "status": reason}))
            if turn.text:
                self.host.emit(AgentSpeech(
                    start, item_id=response_id, response_id=response_id, seq=turn.seq,
                    text="" if reason == EPISODE_END else turn.text, status=reason, duration_s=duration,
                    audio_start_t=start, extra={"finalized_t": now}))
        elif turn.text:
            self.host.emit(AgentSpeech(now, item_id=response_id, response_id=response_id, seq=turn.seq,
                                       text=turn.text, status=reason, duration_s=duration))

    def freeze(self, now: float) -> None:
        """The trial is over: what plays ends here, and the turn in progress is closed."""
        self.player.cut(now, EPISODE_END)
        if self._active is not None:
            response_id, self._active = self._active, None
            self._register(response_id)
            status = "cancelled" if self._turns[response_id].interrupted else EPISODE_END
            self.host.end_response(response_id, status=status)
            self._turn_ended(response_id, status)


def create(host: OutputHost) -> TurnSpeech:
    return TurnSpeech(host)
