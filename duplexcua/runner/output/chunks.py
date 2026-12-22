"""Output of a session that speaks a reply as several audio items (``output_items="chunks"``).

Each item plays like a server item with an explicit end. Speech is reported per reply: one ``agent_speech``
with the whole text once the reply is complete and has started playing, and one ``agent_speech_played`` with
the part that was heard once its playback is over. A reply that was dropped before it played is reported as
unplayed. The strategy also serves the session's playback probe: the session asks what was heard at the moment
it detects the user's speech, which stops playback.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from duplexcua.api import AgentEvent, AudioOut, HeardAudio, OutputTranscript, ResponseDone
from duplexcua.audio.player import BudgetPlayer, EndReason, PlayItem, played_text
from duplexcua.runner.events import AgentSpeech, AgentSpeechPlayed, Diagnostic, PlaybackEnded, PlaybackStarted

from . import OutputHost, OutputStrategy

PROBE_CAUSE = "speech_started"


@dataclass
class _Reply:
    """One spoken reply. ``parts`` are ``(text, samples, item id or None)`` in order; ``played`` the samples
    played of each item whose playback has ended."""

    speech_id: str
    response_id: str | None
    parts: list[tuple[str, int, str | None]] = field(default_factory=list)
    played: dict[str, float] = field(default_factory=dict)
    start_t: float | None = None
    end_t: float | None = None
    text: str = ""
    status: str | None = None
    complete: bool = False  # its text is final
    unreported: bool = False  # complete, queued and not yet playing: reported when it starts
    over: bool = False  # complete, and nothing of it is left to play

    def samples(self) -> int:
        return sum(n for _, n, _ in self.parts)

    def played_samples(self) -> float:
        return sum(self.played.values())

    def heard(self) -> str:
        """The text heard so far. Items play in order, so the played samples are a prefix of the reply."""
        return played_text([(text, n) for text, n, _ in self.parts], self.played_samples())


@dataclass
class _Awaited:
    """The speech a finished response still owes."""

    complete: bool = False
    over: bool = False


class ChunkedSpeech(OutputStrategy):
    """Playback and speech records of replies made of several audio items (module docstring)."""

    def __init__(self, host: OutputHost):
        super().__init__(host)
        self.player = BudgetPlayer(host.rate, self._started, self._ended)
        self._replies: dict[str, _Reply] = {}
        self._by_item: dict[str, _Reply] = {}
        self._awaited: dict[str, _Awaited] = {}  # response id -> its speech, in response order
        host.session.playback_probe = self.heard_now

    # ------------------------------------------------------------------ session events
    async def on_event(self, ev: AgentEvent) -> bool:
        if isinstance(ev, AudioOut):
            self._audio(ev)
            return True
        if isinstance(ev, OutputTranscript):
            if ev.final:
                self._complete(ev)
            return True
        return False

    def response_ended(self, ev: ResponseDone, status: str) -> None:
        if ev.speech_pending:
            self._awaited[ev.response_id] = _Awaited()

    def _reply(self, speech_id: str, response_id: str | None) -> _Reply:
        if speech_id not in self._replies:
            self._replies[speech_id] = _Reply(speech_id, response_id)
        return self._replies[speech_id]

    def _audio(self, ev: AudioOut) -> None:
        reply = self._reply(ev.speech_id or ev.item_id, ev.response_id)
        n = round(len(ev.pcm) // 2 * self.host.rate / ev.sample_rate)
        reply.parts.append((ev.text or "", n, ev.item_id if n else None))
        if n:
            self._by_item[ev.item_id] = reply
            self.player.feed(ev.item_id, ev.response_id, self.host.response_seq(ev.response_id), n)

    def _speech(self, reply: _Reply) -> AgentSpeech:
        return AgentSpeech(self.host.clock.now(), item_id=reply.speech_id, response_id=reply.response_id,
                           seq=self.host.response_seq(reply.response_id), text=reply.text, status=reply.status,
                           duration_s=round(reply.samples() / self.host.rate, 3), audio_start_t=reply.start_t)

    def _queued(self, reply: _Reply) -> bool:
        return any(self._by_item.get(item.item_id) is reply for item in self.player.queue)

    def _complete(self, ev: OutputTranscript) -> None:
        reply = self._reply(ev.item_id, ev.response_id)
        if reply.complete:
            return
        reply.complete, reply.status, reply.text = True, ev.status, ev.text
        if ev.response_id in self._awaited:
            self._awaited[ev.response_id].complete = True
        if reply.text:
            if reply.start_t is None and self._queued(reply):
                reply.unreported = True
            else:
                self.host.emit(self._speech(reply))  # playing; or dropped before it played: never heard
        self._check_over(reply)

    # ------------------------------------------------------------------ playback
    def _started(self, item: PlayItem) -> None:
        self.host.emit(PlaybackStarted(self.host.clock.now(), item_id=item.item_id, response_id=item.response_id,
                                       seq=item.seq))
        reply = self._by_item[item.item_id]
        if reply.start_t is None:
            reply.start_t = item.start_t
            if reply.unreported:
                reply.unreported = False
                self.host.emit(self._speech(reply))

    def _ended(self, item: PlayItem, reason: EndReason, cause: str | None) -> None:
        reply = self._by_item[item.item_id]
        reply.played[item.item_id] = item.played
        reply.end_t = round(self.host.clock.raw(), 3)
        text = next(t for t, _, item_id in reply.parts if item_id == item.item_id)
        self.host.emit(PlaybackEnded(
            self.host.clock.now(), item_id=item.item_id, response_id=item.response_id, seq=item.seq, reason=reason,
            cause=cause, start_t=item.start_t, played_ms=item.played_ms(self.host.rate),
            received_ms=item.received_ms(self.host.rate),
            extra={"played_text": played_text([(text, item.received)], item.played)}))
        if reason == "finished":
            self._check_over(reply)

    def _check_over(self, reply: _Reply) -> None:
        if reply.over or not reply.complete or self._queued(reply):
            return
        reply.over = True
        if reply.response_id in self._awaited:
            self._awaited[reply.response_id].over = True
        if reply.start_t is not None:
            played = reply.played_samples()
            self.host.emit(AgentSpeechPlayed(
                self.host.clock.now(), item_id=reply.speech_id, response_id=reply.response_id,
                seq=self.host.response_seq(reply.response_id), played_text=reply.heard(),
                played_ms=int(played * 1000 // self.host.rate),
                extra={"played_duration": round(played / self.host.rate, 3), "audio_start_t": reply.start_t,
                       "audio_end_t": reply.end_t}))

    def _settle(self, reply: _Reply) -> None:
        """Playback of the reply cannot go on (interruption, end of the trial)."""
        if reply.unreported:
            reply.unreported = False
            self.host.emit(self._speech(reply))
        self._check_over(reply)

    def heard_now(self) -> list[HeardAudio]:
        """The session's playback probe: stop playback and say what was heard of every unfinished item."""
        heard = self.player.interrupt(self.host.clock.raw(), PROBE_CAUSE)
        touched: dict[str, _Reply] = {}
        for item in heard:
            reply = self._by_item[item.item_id]
            touched[reply.speech_id] = reply
            data = {"item_id": reply.speech_id, "audio_item_id": item.item_id, "cause": PROBE_CAUSE}
            if item.started:
                self.host.emit(Diagnostic(self.host.clock.now(), name="audio_truncate", data={
                    **data, "audio_end_ms": int(reply.played_samples() * 1000 // self.host.rate),
                    "audio_item_end_ms": item.played_ms, "kept_text": reply.heard()}))
            else:
                self.host.emit(Diagnostic(self.host.clock.now(), name="audio_item_dropped", data=data))
        for reply in touched.values():
            self._settle(reply)
        return heard

    def freeze(self, now: float) -> None:
        self.player.stop(now)
        for reply in self._replies.values():
            self._settle(reply)

    # ------------------------------------------------------------------ what the trial asks
    def output_pending(self) -> bool:
        return any(not speech.over for speech in self._awaited.values())

    def speech_owed(self, response_id: str | None) -> bool:
        """Whether the speech of ``response_id`` has not been played to its end, or the speech of an earlier
        response has not been produced."""
        for rid, speech in self._awaited.items():
            if rid == response_id:
                return not speech.over
            if not speech.complete:
                return True
        return False


def create(host: OutputHost) -> ChunkedSpeech:
    return ChunkedSpeech(host)
