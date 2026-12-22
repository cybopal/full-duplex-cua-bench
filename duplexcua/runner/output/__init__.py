"""Output strategies: how a protocol's output audio becomes playback and speech records.

Protocols delimit their output in different ways (:class:`~duplexcua.api.SessionInfo`
``output_items`` / ``output_end``). The reference form, items announced by the server and closed by an explicit
end, is handled by the voice link itself. Every other form has an :class:`OutputStrategy`: it owns the player,
consumes the session's output events and reports playback, speech and (for a continuous stream) voice
responses through the link.

==================  ================  =====================================================================
``output_items``    ``output_end``    strategy
==================  ================  =====================================================================
``chunks``          ``item_done``     :mod:`.chunks`: a reply spoken as several items, speech reported per reply
``per_response``    ``exhaustion``    :mod:`.response`: one item per response, a new one after an underrun
``per_response``    ``response_done`` :mod:`.turn`: playback intervals of a turn, speech reported per turn
``per_response``    ``item_done``     :mod:`.segment`: items the session cut out of its output by silence
``stream``          ``exhaustion``    :mod:`.stream`: voice runs found in one continuous stream
``stream``          ``item_done``     :mod:`.runs`: voice runs of a continuous stream, each played like an item
==================  ================  =====================================================================
"""
from __future__ import annotations

from importlib import import_module
from typing import Any, Protocol, Sequence

from duplexcua.api import AgentEvent, AgentSession, ResponseDone, SessionInfo, SpeechSpan
from duplexcua.runner.events import LinkEvent

STRATEGIES = {("chunks", "item_done"): "chunks", ("per_response", "exhaustion"): "response", ("per_response", "response_done"): "turn",
              ("per_response", "item_done"): "segment", ("stream", "exhaustion"): "stream",
              ("stream", "item_done"): "runs"}


class OutputHost(Protocol):
    """What a strategy uses of the voice link."""

    info: SessionInfo
    session: AgentSession
    rate: int
    tick_s: float

    @property
    def clock(self) -> Any: ...

    def emit(self, event: LinkEvent) -> None: ...

    def latest_seq(self) -> int: ...

    def response_seq(self, response_id: str | None) -> int | None: ...

    def begin_response(self, response_id: str, *, kind: str = "model", t: float | None = None,
                       requested: bool = False) -> int:
        """Register a response the strategy found itself and report its start; returns its ``seq``."""

    def end_response(self, response_id: str, *, status: str, t: float | None = None, kind: str = "model",
                     latency_from: float | None = None) -> None:
        """Report the end of a response registered with :meth:`begin_response`."""


class OutputStrategy:
    """Base of the strategies. ``player`` advances with the link's playback tick."""

    player: Any

    def __init__(self, host: OutputHost):
        self.host = host

    async def on_event(self, ev: AgentEvent) -> bool:
        """Handle a session event. True: the link does nothing more with it."""
        return False

    def response_status(self, ev: ResponseDone) -> str:
        """The status a response ends with, decided before its end is reported."""
        return ev.status

    def response_ended(self, ev: ResponseDone, status: str) -> None:
        """A response's end was reported."""

    def tick(self, now: float) -> None:
        self.player.advance(now)

    def last_playback_t(self, now: float) -> float | None:
        """The last trial time at which samples were played, given a tick at ``now``."""
        return now if self.player.playing else None

    def speech_spans(self, now: float) -> Sequence[SpeechSpan]:
        """The agent's speech so far, for the answer window of an ask item."""
        return ()

    def freeze(self, now: float) -> None:
        """The trial is over: end what is playing and report what is still owed."""
        self.player.stop(now)

    def output_pending(self) -> bool:
        """Whether a finished response still has speech to produce or to play."""
        return False

    def speech_owed(self, response_id: str | None) -> bool:
        """Whether a completion declared by ``response_id`` should wait for speech (see
        ``TrialPolicy.finish_speech_wait_s``)."""
        return False


def output_strategy(host: OutputHost) -> OutputStrategy | None:
    """The strategy for the host's session, or None for the reference form the link handles itself."""
    name = STRATEGIES.get((host.info.output_items, host.info.output_end))
    if name is None:
        return None
    return import_module(f"{__name__}.{name}").create(host)
