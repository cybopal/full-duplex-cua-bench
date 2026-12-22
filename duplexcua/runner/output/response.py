"""Output of a session whose audio is tied to responses but never marked complete
(``output_items="per_response"``, ``output_end="exhaustion"``).

Buffered audio plays on the wall clock to exhaustion. The first playback item of a response carries the
response's id; audio that arrives after that item has played out starts a new item ``<response id>/pcm/<n>``.

The end of a response says whether its audio is still wanted. A response that ends as ``cancelled`` while audio
of it is still unplayed is cut there (``cut_source="server"``). A protocol that does not say whether it cut the
response sets ``ResponseDone.interrupted_if_buffered``: unplayed audio then means that it did, the response is
recorded as ``cancelled`` and playback is cut (``cut_source="local_inference"``). Otherwise the audio plays out.

Speech is reported once per response, when the session delivers the final transcript: with its playback start
if the response's audio has started, when its playback starts if the audio is still queued, and as unplayed if
it was cut before it played or had no audio. When the trial is over, playing items end, queued speech is
reported as unplayed and every response still open ends as ``incomplete`` with the text received so far.
"""
from __future__ import annotations

from dataclasses import dataclass

from duplexcua.api import AgentEvent, AudioEnd, AudioOut, OutputTranscript, ResponseDone, ResponseStarted
from duplexcua.audio.player import EndReason, OnsetPlayer, PlayItem
from duplexcua.runner.events import AgentSpeech, Diagnostic, PlaybackEnded, PlaybackStarted

from . import OutputHost, OutputStrategy

SEGMENT_ID = "{response_id}/pcm/{n}"
CUT_CAUSE = "response_done"
TOOLS_KIND = "tools"  # a response that only carries tool calls has no speech


@dataclass
class _Spoken:
    """One spoken response. ``item_id`` is its current playback item, ``samples`` all audio received for it."""

    response_id: str
    item_id: str
    segment: int = 1
    samples: int = 0
    text: str = ""
    audio_done: bool = False
    status: str | None = None  # set when the response ended
    reported: bool = False  # its speech was reported
    cut: str | None = None  # who cut it, decided when its end status is


class ResponseAudio(OutputStrategy):
    """Playback and speech records of responses whose audio plays to exhaustion (module docstring)."""

    def __init__(self, host: OutputHost):
        super().__init__(host)
        self.player = OnsetPlayer(host.rate, self._started, self._ended, self._dropped)
        self._spoken: dict[str, _Spoken] = {}
        self._open: dict[str, _Spoken] = {}  # responses that have not ended, in start order
        self._pending: dict[str, AgentSpeech] = {}  # first item id -> speech reported when it starts playing

    # ------------------------------------------------------------------ session events
    async def on_event(self, ev: AgentEvent) -> bool:
        if isinstance(ev, ResponseStarted):
            if ev.kind != TOOLS_KIND:
                self._open[ev.response_id] = self._response(ev.response_id)
            return False  # the link registers the response
        if isinstance(ev, AudioOut):
            self._audio(ev)
        elif isinstance(ev, AudioEnd):
            self._response(ev.response_id).audio_done = True
        elif isinstance(ev, OutputTranscript):
            r = self._response(ev.response_id)
            if ev.final:
                self._report(r, ev.text, ev.status or r.status or self._provisional_status(r))
            else:
                r.text += ev.text
        else:
            return False
        return True

    def _response(self, response_id: str) -> _Spoken:
        if response_id not in self._spoken:
            self._spoken[response_id] = _Spoken(response_id, response_id)
        return self._spoken[response_id]

    @staticmethod
    def _provisional_status(r: _Spoken) -> str:
        return "completed" if r.audio_done else "incomplete"

    def _audio(self, ev: AudioOut) -> None:
        n = len(ev.pcm) // 2
        if not n:
            return
        r = self._response(ev.response_id)
        r.samples += n
        if r.response_id not in self._open:
            return  # audio of a response that has ended is not played
        self.player.advance_playing(self.host.clock.raw())  # settle the old buffer before crediting new samples
        if self.player.exhausted(r.item_id):
            r.segment += 1
            r.item_id = SEGMENT_ID.format(response_id=r.response_id, n=r.segment)
        self.player.feed(r.item_id, r.response_id, self.host.response_seq(r.response_id), n)

    def _report(self, r: _Spoken, text: str, status: str) -> None:
        """Report the speech of a response, once: playing (or played), waiting to play, or never played."""
        if r.reported or not text:
            return
        r.reported = True
        speech = AgentSpeech(self.host.clock.now(), item_id=r.item_id, response_id=r.response_id,
                             seq=self.host.response_seq(r.response_id), text=text, status=status,
                             duration_s=round(r.samples / self.host.rate, 3))
        first_item = r.response_id
        if first_item in self.player.started:
            self.host.emit(AgentSpeech(**{**speech.__dict__, "audio_start_t": self.player.started[first_item]}))
        elif self.player.queued(first_item):
            self._pending[first_item] = speech
        else:
            self.host.emit(speech)  # cut before it played, or no audio: never heard

    # ------------------------------------------------------------------ response end
    def response_status(self, ev: ResponseDone) -> str:
        r = self._spoken.get(ev.response_id)
        if r is None or ev.response_id not in self._open:
            return ev.status
        self.player.advance_playing(self.host.clock.raw())
        buffered = self.player.queued(r.item_id)
        cancelled = ev.status == "cancelled"
        inferred = buffered and ev.interrupted_if_buffered
        r.cut = ("server" if cancelled else "local_inference") if buffered and (cancelled or inferred) else None
        r.status = "cancelled" if cancelled or inferred else ev.status
        return r.status

    def response_ended(self, ev: ResponseDone, status: str) -> None:
        r = self._open.pop(ev.response_id, None)
        if r is None or r.cut is None:
            return
        self.player.cut(self.host.clock.raw(), r.item_id, CUT_CAUSE, r.cut)
        speech = self._pending.pop(r.response_id, None)
        if speech is not None:
            self.host.emit(AgentSpeech(**{**speech.__dict__, "t": self.host.clock.now()}))

    # ------------------------------------------------------------------ playback reports
    def _started(self, item: PlayItem) -> None:
        self.host.emit(PlaybackStarted(round(item.onset, 3), item_id=item.item_id, response_id=item.response_id,
                                       seq=item.seq))
        speech = self._pending.pop(item.item_id, None)
        if speech is not None:
            self.host.emit(AgentSpeech(**{**speech.__dict__, "t": self.host.clock.now(),
                                          "audio_start_t": item.start_t}))

    def _ended(self, item: PlayItem, reason: EndReason, cause: str | None) -> None:
        rate = self.host.rate
        self.host.emit(PlaybackEnded(
            round(item.end_t, 3), item_id=item.item_id, response_id=item.response_id, seq=item.seq, reason=reason,
            cause=cause, start_t=item.start_t, played_ms=item.played_ms(rate), received_ms=item.received_ms(rate),
            end_t=item.end_t, extra={"cut_source": item.cut_source}))

    def _dropped(self, item: PlayItem, now: float, cause: str) -> None:
        self.host.emit(Diagnostic(round(now, 3), name="audio_item_dropped", data={
            "item_id": item.item_id, "response_id": item.response_id, "cause": cause,
            "cut_source": item.cut_source}))

    # ------------------------------------------------------------------ end of the trial
    def freeze(self, now: float) -> None:
        self.player.stop(now)
        for speech in self._pending.values():
            self.host.emit(AgentSpeech(**{**speech.__dict__, "t": self.host.clock.now()}))
        self._pending.clear()
        for r in self._open.values():
            self._report(r, r.text, self._provisional_status(r))
            self.host.end_response(r.response_id, status="incomplete")
        self._open.clear()


def create(host: OutputHost) -> ResponseAudio:
    return ResponseAudio(host)
