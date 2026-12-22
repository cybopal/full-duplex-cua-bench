"""Simulated playback of the agent's audio, without a sound device.

The benchmark needs to know what the user has heard at every moment: playback decides when the agent is
speaking, how much of an interrupted item was played and when a turn is over. A :class:`Player` receives sample
counts, advances with the trial clock and reports item starts and ends.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Literal, Protocol, Sequence

from duplexcua.api import HeardAudio

EndReason = Literal["finished", "interrupted", "episode_end"]


@dataclass
class PlayItem:
    """One output item in the playback queue. ``received`` / ``played`` are in samples; ``done`` means no more
    audio is coming; ``start_t`` is when playback of the item began (None: not yet). ``end_t`` is when it ended,
    for players that know the true end (None: the time the end was noticed). ``onset`` is the unrounded start,
    ``gaps`` the silence played inside the item after underruns; ``cut_source`` says who cut an interrupted
    item; ``stream_start_ms`` / ``voiced_stream_end_ms`` are positions in a continuous output stream."""

    item_id: str
    response_id: str | None
    seq: int | None
    received: int = 0
    played: float = 0.0
    done: bool = False
    start_t: float | None = None
    end_t: float | None = None
    onset: float | None = None
    gaps: float = 0.0
    cut_source: str | None = None
    stream_start_ms: float | None = None
    voiced_stream_end_ms: float | None = None

    def played_ms(self, rate: int) -> int:
        return int(self.played * 1000 // rate)

    def received_ms(self, rate: int) -> int:
        return int(self.received * 1000 // rate)


class Player(Protocol):
    """Playback strategy interface."""

    rate: int

    @property
    def playing(self) -> bool:
        """True while an item is queued or playing."""

    def feed(self, item_id: str, response_id: str | None, seq: int | None, n_samples: int) -> None: ...

    def mark_done(self, item_ids: Iterable[str]) -> None: ...

    def advance(self, now: float) -> None:
        """Play up to trial time ``now``."""

    def interrupt(self, now: float, cause: str) -> list[HeardAudio]:
        """Stop at once. Returns what was heard of every queued item, in queue order."""

    def stop(self, now: float) -> None:
        """The trial ended: the playing item ends here."""


class BudgetPlayer:
    """Plays items one after another: each call to :meth:`advance` plays ``(now - last) * rate`` samples.

    An underrun stalls playback (the position never passes the samples received). An item ends only when all
    of it has played and it was marked done. For protocols whose output items are closed by an explicit end
    event.
    """

    def __init__(self, rate: int, on_start: Callable[[PlayItem], None],
                 on_end: Callable[[PlayItem, EndReason, str | None], None]):
        self.rate = rate
        self.queue: list[PlayItem] = []
        self.started: dict[str, float] = {}  # item_id -> playback start
        self._last: float | None = None
        self._on_start, self._on_end = on_start, on_end

    @property
    def playing(self) -> bool:
        return bool(self.queue)

    def queued(self, item_id: str) -> bool:
        return any(item.item_id == item_id for item in self.queue)

    def feed(self, item_id: str, response_id: str | None, seq: int | None, n_samples: int) -> None:
        item = next((x for x in self.queue if x.item_id == item_id), None)
        if item is None:
            item = PlayItem(item_id, response_id, seq)
            self.queue.append(item)
        item.received += n_samples

    def mark_done(self, item_ids: Iterable[str]) -> None:
        ids = set(item_ids)
        for item in self.queue:
            if item.item_id in ids:
                item.done = True

    def advance(self, now: float) -> None:
        budget = (now - self._last) * self.rate if self._last is not None else 0.0
        self._last = now
        while self.queue:
            item = self.queue[0]
            if item.start_t is None:
                item.start_t = self.started[item.item_id] = round(now, 3)
                self._on_start(item)
            step = min(budget, item.received - item.played)
            item.played += step
            budget -= step
            if item.played < item.received or not item.done:
                return  # this tick's time is used up, or an underrun: wait for more audio
            self._on_end(self.queue.pop(0), "finished", None)

    def interrupt(self, now: float, cause: str) -> list[HeardAudio]:
        self.advance(now)
        heard = []
        for item in self.queue:
            if item.start_t is not None:
                self._on_end(item, "interrupted", cause)
            heard.append(HeardAudio(item.item_id, item.response_id, item.played_ms(self.rate),
                                    started=item.start_t is not None))
        self.queue = []
        return heard

    def stop(self, now: float) -> None:
        self.advance(now)
        for item in self.queue:
            if item.start_t is not None:
                self._on_end(item, "episode_end", None)
        self.queue = []


PLAYED_EPSILON = 1e-6  # samples: what floating-point tick budgets may leave of an item that has played out


class TrackingBudgetPlayer(BudgetPlayer):
    """A :class:`BudgetPlayer` that knows when samples were last played.

    For protocols whose item end is inferred some time after the audio stopped: an item that finished is
    reported with ``end_t`` at the last tick that played its samples, not at the tick the end was noticed.
    """

    def __init__(self, rate: int, on_start: Callable[[PlayItem], None],
                 on_end: Callable[[PlayItem, EndReason, str | None], None]):
        super().__init__(rate, on_start, self._ended)
        self._report_end = on_end
        self.last_play_t: float | None = None  # the last tick that played samples of any item
        self._play_end: dict[str, float] = {}
        self._last_played: dict[str, float] = {}

    def item_end_t(self, item_id: str) -> float | None:
        """The last tick that played samples of the item, or the projected end of audio still buffered; None
        when the item has not started."""
        if item_id not in self.started:
            return None
        for item in self.queue:
            if item.item_id == item_id and item.received > item.played:
                return self._last + (item.received - item.played) / self.rate
        return self._play_end.get(item_id, self.started[item_id])

    def _track(self, item: PlayItem) -> None:
        if item.received - item.played < PLAYED_EPSILON:
            item.played = item.received
        if item.played > self._last_played.get(item.item_id, 0):
            self._last_played[item.item_id] = item.played
            self._play_end[item.item_id] = self.last_play_t = self._last

    def advance(self, now: float) -> None:
        super().advance(now)
        if self.queue:
            self._track(self.queue[0])

    def _ended(self, item: PlayItem, reason: EndReason, cause: str | None) -> None:
        self._track(item)
        item.end_t = self.item_end_t(item.item_id) if reason == "finished" else self._last
        self._report_end(item, reason, cause)


class OnsetPlayer:
    """Plays buffered audio on the wall clock, for protocols that never say an item's audio is complete.

    An item plays from its onset to ``onset + received / rate`` and ends when it is exhausted; audio that
    arrives later belongs to a new item (the caller names it). An idle player starts its next item on a
    playback tick; an item queued behind another starts at that one's last sample. Starts and ends are
    reported with their true times (``PlayItem.onset``, ``PlayItem.end_t``).
    """

    def __init__(self, rate: int, on_start: Callable[[PlayItem], None],
                 on_end: Callable[[PlayItem, EndReason, str | None], None],
                 on_drop: Callable[[PlayItem, float, str], None]):
        self.rate = rate
        self.queue: list[PlayItem] = []
        self.started: dict[str, float] = {}  # item_id -> playback start
        self._on_start, self._on_end, self._on_drop = on_start, on_end, on_drop

    @property
    def playing(self) -> bool:
        return bool(self.queue)

    def queued(self, item_id: str) -> bool:
        return any(item.item_id == item_id for item in self.queue)

    def exhausted(self, item_id: str) -> bool:
        """The item started and is no longer queued: later audio needs a new item."""
        return item_id in self.started and not self.queued(item_id)

    def advance_playing(self, now: float) -> None:
        """Account for the time since the last tick, without starting an idle player."""
        if self.queue and self.queue[0].start_t is not None:
            self.advance(now)

    def feed(self, item_id: str, response_id: str | None, seq: int | None, n_samples: int) -> PlayItem:
        item = next((x for x in self.queue if x.item_id == item_id), None)
        if item is None:
            item = PlayItem(item_id, response_id, seq)
            self.queue.append(item)
        item.received += n_samples
        return item

    def advance(self, now: float) -> None:
        onset = now
        while self.queue:
            item = self.queue[0]
            if item.start_t is None:
                item.onset = onset
                item.start_t = self.started[item.item_id] = round(onset, 3)
                self._on_start(item)
            end = item.onset + item.received / self.rate
            if now < end:
                item.played = (now - item.onset) * self.rate
                return
            item.played = item.received
            item.end_t = end
            self._on_end(self.queue.pop(0), "finished", None)
            onset = end

    def cut(self, now: float, item_id: str, cause: str, cut_source: str) -> None:
        """Settle playback, then stop the item, or drop it if it never started."""
        self.advance_playing(now)
        item = next((x for x in self.queue if x.item_id == item_id), None)
        if item is None:
            return
        self.queue.remove(item)
        item.cut_source = cut_source
        if item.start_t is None:
            self._on_drop(item, now, cause)
        else:
            item.end_t = now
            self._on_end(item, "episode_end" if cause == "episode_end" else "interrupted", cause)

    def stop(self, now: float) -> None:
        self.advance_playing(now)
        for item in list(self.queue):
            self.cut(now, item.item_id, "episode_end", "local")


class TurnPlayer:
    """Plays the audio of model turns on the wall clock, for protocols that mark only the end of a turn.

    Items are playback intervals of a turn, named ``<response id>-<n>``: a new interval starts when audio of
    a turn arrives and the newest queued item belongs to another turn (or nothing is queued). Audio that
    arrives for an interval that has played out but not ended continues it after a gap. The last item of a
    turn that is still open waits one tick for more audio before it ends. ``turn_over(response_id)`` says
    whether a turn has ended.
    """

    def __init__(self, rate: int, tick_s: float, on_start: Callable[[PlayItem], None],
                 on_end: Callable[[PlayItem, EndReason, str | None], None],
                 on_drop: Callable[[PlayItem, str], None], turn_over: Callable[[str | None], bool]):
        self.rate, self.tick_s = rate, tick_s
        self.queue: list[PlayItem] = []
        self.started: dict[str | None, float] = {}  # response id -> start of its first interval
        self.intervals: dict[str | None, int] = {}
        self._last: float | None = None
        self._on_start, self._on_end, self._on_drop, self._turn_over = on_start, on_end, on_drop, turn_over

    @property
    def playing(self) -> bool:
        return bool(self.queue)

    def queued(self, response_id: str | None) -> bool:
        return any(item.response_id == response_id for item in self.queue)

    def feed(self, response_id: str, seq: int | None, n_samples: int) -> None:
        if not self.queue or self.queue[-1].response_id != response_id:
            self.intervals[response_id] = self.intervals.get(response_id, 0) + 1
        item_id = f"{response_id}-{self.intervals[response_id]}"
        if self.queue:
            head = self.queue[0]
            if head.item_id == item_id and head.start_t is not None and head.played == head.received:
                head.gaps = self._last - head.onset - head.received / self.rate
        item = next((x for x in self.queue if x.item_id == item_id), None)
        if item is None:
            item = PlayItem(item_id, response_id, seq)
            self.queue.append(item)
        item.received += n_samples

    def advance(self, now: float) -> None:
        cursor = self._last if self._last is not None else now
        self._last = now
        while self.queue:
            item = self.queue[0]
            if item.start_t is None:
                item.onset, item.gaps = cursor, 0.0
                item.start_t = round(cursor, 3)
                self.started.setdefault(item.response_id, item.start_t)
                self._on_start(item)
            stop = item.onset + item.gaps + item.received / self.rate
            if now < stop:
                item.played = max(0, now - item.onset - item.gaps) * self.rate
                return
            item.played = item.received
            if len(self.queue) == 1 and not self._turn_over(item.response_id) and now < stop + self.tick_s:
                return  # adjacent packets of an open turn form one item
            self._end(self.queue.pop(0), "finished", None)
            cursor = stop

    def _end(self, item: PlayItem, reason: EndReason, cause: str | None) -> None:
        item.end_t = item.onset + item.gaps + item.played / self.rate
        self._on_end(item, reason, cause)

    def cut(self, now: float, cause: str) -> None:
        """Stop everything: items that never started are dropped, the playing one ends here."""
        self.advance(now)
        for item in self.queue:
            if item.start_t is None:
                self._on_drop(item, cause)
            elif item.played == item.received:
                self._end(item, "finished", None)
            else:
                self._end(item, "episode_end" if cause == "episode_end" else "interrupted", cause)
        self.queue.clear()

    def stop(self, now: float) -> None:
        self.cut(now, "episode_end")


def played_text(parts: Sequence[tuple[str, float]], played: float) -> str:
    """The part of a reply heard after ``played`` samples of playback. ``parts`` are ``(text, samples)`` in
    order; the part in progress counts by its played fraction of characters."""
    left, out = played, ""
    for text, n in parts:
        if n <= left:
            out, left = out + text, left - n
            continue
        return out + text[:int(len(text) * left / n)]
    return out


class ElapsedPlayer(BudgetPlayer):
    """Advance from the item's onset, catching up after an underrun."""

    def cancel(self, now: float, response_id: str, cause: str) -> None:
        """End only the cancelled response, including its silent items waiting behind another reply."""
        for item in list(self.queue):
            if item.response_id != response_id:
                continue
            self.queue.remove(item)
            if item.start_t is not None:
                self._advance_item(item, now)
            self._on_end(item, "interrupted", cause)

    def _advance_item(self, item: PlayItem, now: float) -> None:
        position = min(item.received, int(max(0, now - item.start_t) * self.rate))
        item.played = max(item.played, position)

    def advance(self, now: float) -> None:
        while self.queue:
            item = self.queue[0]
            if item.start_t is None:
                item.start_t = self.started[item.item_id] = now
                self._on_start(item)
            self._advance_item(item, now)
            if not (item.done and item.played >= item.received):
                return
            self._on_end(self.queue.pop(0), "finished", None)
