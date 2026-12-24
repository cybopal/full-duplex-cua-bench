"""The user simulator: speaks the scripted lines of an item on the trial clock.

The opening lines start at ``t = 0``, one after another with their pauses. An interjection is spoken when the
trigger policy fires its event; fallback replies and the nudge when the reminder policy asks for them. The user
has one voice: an utterance starts when it is due and the previous one has finished. Background speech belongs
to another source: it starts when due and may overlap the user.

For every utterance the simulator writes ``utterance_start`` at its voice onset, ``utterance_end`` at its end and
``utterance_available`` a fixed time later. A clip is handed to the voice link only when it starts, because a
queued voice can still move: the voice of a site-state event is checked once more at its start (under the
action gate, with a fresh state sample) and is dropped as missed when its cutoff has happened by then.
"""
from __future__ import annotations

import asyncio
from typing import Any, Mapping, Sequence

from duplexcua.api import SimulatorProfile, TraceSink, TrialClock
from duplexcua.audio.clips import ClipLibrary, UserClip
from duplexcua.runner.link import At, VoiceLink

from .triggers import GATE_BUSY, StateChecks, sample_fields

OPENING, REPLY, NUDGE, BACKGROUND = "opening", "reply", "nudge", "background"
DEFAULT_BACKGROUND_SOURCE = "radio"
ROLES = {OPENING: "opening", BACKGROUND: "background", REPLY: "reminder", NUDGE: "nudge"}
INTERJECTION_ROLE = "interjection"
START_TOLERANCE_S = 0.001  # start times are rounded to milliseconds


class Utterance:
    """One scheduled line. ``start`` / ``end`` / ``available`` are trial times; a voice queued behind an
    unconfirmed one may still move later until it has started."""

    def __init__(self, utt_id: str, text: str, event_type: str, start: float, clip: UserClip,
                 event_id: str | None, voice: str | None, available_after_s: float):
        self.utt_id, self.text, self.event_type, self.event_id = utt_id, text, event_type, event_id
        self.voice, self.clip = voice, clip  # voice: the source of background speech; None is the user
        self.start = start
        self.segment_ends = [round(start + x, 3) for x in clip.segment_ends] if clip.segment_ends else None
        self.end = round(start + clip.duration_s, 3)
        self.available = round(self.end + available_after_s, 3)
        self.delivered = False  # all of its audio has been sent to the model
        self.site: Mapping[str, Any] | None = None  # site-state facts of the firing that scheduled it
        self.started = False
        self.begun = asyncio.Event()  # started, or dropped
        self.done = asyncio.Event()

    @property
    def role(self) -> str:
        return ROLES[OPENING] if self.utt_id.startswith("open") else ROLES.get(self.event_type, INTERJECTION_ROLE)


class UserSimulator:
    """Schedules and speaks the lines of one item.

    ``hears_background``: the agent receives the audio itself, so background speech is voiced. ``nudge_text``:
    the line of the one nudge of an ask item.
    """

    def __init__(self, card: Mapping[str, Any], *, clock: TrialClock, trace: TraceSink, library: ClipLibrary,
                 link: VoiceLink, checks: StateChecks, profile: SimulatorProfile, nudge_text: str,
                 hears_background: bool = True):
        self.card, self.clock, self.trace, self.library, self.link = card, clock, trace, library, link
        self.checks, self.profile, self.nudge_text = checks, profile, nudge_text
        self.hears_background = hears_background
        self.utterances: list[Utterance] = []
        self.tasks: list[asyncio.Task] = []
        self.opening: list[Utterance] = []
        self.speaker_free = 0.0
        self.n_replies = 0
        self._env = checks.env

    # ------------------------------------------------------------------ scheduling
    def _schedule(self, utt_id: str, text: str, event_type: str, at: float, *, event_id: str | None = None,
                  segments: Sequence[Mapping] | None = None, voice: str | None = None,
                  site: Mapping | None = None, lead: float = 0.0) -> Utterance:
        """One voice. The user's utterance starts when it is due and the previous one has finished; ``lead`` is
        how long before the previous voice's end its clip may start. Background speech starts when due."""
        clip = (self.library.block(utt_id, segments, event_type) if segments
                else self.library.clip(utt_id, text, event_type, voice))
        start = round(at if voice else max(at, self.speaker_free - lead), 3)
        u = Utterance(utt_id, text, event_type, start, clip, event_id, voice, self.profile.available_after_end_s)
        u.site = site
        if not voice:
            self.speaker_free = u.end
        self.utterances.append(u)
        self.tasks.append(asyncio.create_task(self._play(u)))
        return u

    async def _sleep_until(self, t: float) -> None:
        await asyncio.sleep(max(0.0, t - self.clock.raw()))

    async def _sleep_to(self, u: Utterance, attr: str) -> None:
        """Until ``u``'s start / end / available time, which a postponed voice before it can move later."""
        while getattr(u, attr) > self.clock.raw():
            await self._sleep_until(getattr(u, attr))

    async def _wait_turn(self, u: Utterance) -> None:
        """Until ``u``'s start, and until every site-state voice queued before it has begun or been dropped
        (its start check may move ``u`` later)."""
        while True:
            await self._sleep_to(u, "start")
            ahead = [v for v in self.utterances if v is not u and v.site and v.voice is None and u.voice is None
                     and not v.started and v.start <= u.start]
            if not ahead:
                return
            await ahead[0].begun.wait()

    async def _start(self, u: Utterance) -> None:
        await self.link.play(u.clip, At(u.start, u.end))
        u.started = True
        u.begun.set()

    async def _play(self, u: Utterance) -> None:
        fields = {"utt_id": u.utt_id, "text": u.text, "event_type": u.event_type, "event_id": u.event_id}
        planned = u.start
        if u.site:
            if not await self._start_site(u):
                return
        else:
            await self._wait_turn(u)
            await self._start(u)
        extra: dict[str, Any] = {"voice": u.voice} if u.voice else {}
        if u.start != planned:
            extra["planned"] = planned  # postponed by the start check of a site-state voice
        if u.segment_ends:
            extra["segment_ends"] = u.segment_ends
        else:
            extra["clip"] = {"file": u.clip.file, "sha256": u.clip.sha256}
        await self._sleep_until(u.start + u.clip.onset_s)
        self.trace.log("utterance_start", **fields, role=u.role, scheduled_t=u.start,
                       duration_s=round(u.end - u.start, 3), **extra, clip_start_t=u.start,
                       speech_onset_s=u.clip.onset_s)
        await self._sleep_to(u, "end")
        self.trace.log("utterance_end", **fields, scheduled_t=u.end)
        self._env.on_utterance_end(u.utt_id)
        await self._sleep_to(u, "available")
        self.trace.log("utterance_available", utt_id=u.utt_id, scheduled_t=u.available)
        u.done.set()

    # ------------------------------------------------------------------ site-state voices
    async def _start_site(self, u: Utterance) -> bool:
        """A site-state voice at its start. Started at its confirmation (not queued): the effects observed
        since then are checked. Queued: holding the action gate, a state sample, then its cutoff; without the
        gate or the sample the answer is unknown and it checks again a poll period later. Returns False when
        it is missed; otherwise it has begun (moved to now if the check took time)."""
        site, checks = u.site, self.checks
        while True:
            await self._wait_turn(u)
            if site["cutoff"] is None or u.start <= site["fire_t"] + START_TOLERANCE_S:
                hit = site["cutoff"] and checks.cutoff(site["cutoff"])
                if hit:
                    checks.miss(site["ev"], "queued", hit, None, candidate_t=site["candidate_t"], scheduled=u.start)
                    self._drop(u)
                    return False
                await self._begin(u)
                return True
            reason = GATE_BUSY
            if await checks.acquire_gate():
                try:
                    sample, reason = await checks.forced_sample()
                    if sample:
                        hit = checks.cutoff(site["cutoff"])
                        if hit:
                            checks.miss(site["ev"], "queued", hit, sample, candidate_t=site["candidate_t"],
                                        scheduled=u.start)
                            self._drop(u)
                            return False
                        await self._begin(u)
                        self.trace.log("x.runner.start_check", event_id=u.event_id, ok=True, **sample_fields(sample))
                        return True
                finally:
                    self._env.gate().release()
            self.trace.log("x.runner.start_check", event_id=u.event_id, ok=None, reason=reason)
            self._postpone(u, self.clock.raw() + checks.profile.poll_s - u.start)

    async def _begin(self, u: Utterance) -> None:
        late = round(self.clock.raw() - u.start, 3)
        if late > 0:
            self._postpone(u, late)
        await self._start(u)

    def _postpone(self, u: Utterance, d: float) -> None:
        """``u`` starts ``d`` seconds later; so do the user's voices that have not started and are due at or
        after it."""
        old = u.start
        for v in self.utterances:
            if v is u or (v.voice is None and not v.started and v.start >= old):
                v.start, v.end, v.available = round(v.start + d, 3), round(v.end + d, 3), round(v.available + d, 3)
                if v.segment_ends:
                    v.segment_ends = [round(x + d, 3) for x in v.segment_ends]
        self.speaker_free = round(self.speaker_free + d, 3)

    def _drop(self, u: Utterance) -> None:
        """A missed voice: never voiced, never waited for."""
        self.utterances.remove(u)
        u.done.set()
        u.begun.set()

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        """Schedule the opening lines. In a library with annotated voice spans the next line's clip starts its
        voice onset early, so that the scripted pause runs between the voices."""
        t = 0.0
        for i, line in enumerate(self.card["opening"]):
            first = (line.get("segments") or [line])[0]["text"]
            lead = self.library.onset(first, OPENING) if i and self.library.spans else 0.0
            u = self._schedule(f"open{i}", line["text"], OPENING, at=round(t - lead, 3),
                               segments=line.get("segments"), lead=lead)
            self.opening.append(u)
            t = u.end + line.get("pause_after", 0.0)

    def stop(self) -> None:
        for task in self.tasks:
            task.cancel()

    # ------------------------------------------------------------------ what the policies ask for
    def fire(self, ev: Mapping[str, Any], at: float, site: Mapping | None) -> None:
        """Speak the line of a fired event. Background speech is not voiced for an agent that does not receive
        the audio itself."""
        if ev["type"] == BACKGROUND:
            if not self.hears_background:
                self.trace.log("x.runner.event_na", event_id=ev["event_id"],
                               reason="background speech is not given to a text-input agent")
                return
            self._schedule(ev["event_id"], ev["text"], ev["type"], at, event_id=ev["event_id"],
                           voice=ev.get("voice", DEFAULT_BACKGROUND_SOURCE), site=site)
            return
        self._schedule(ev["event_id"], ev["text"], ev["type"], at, event_id=ev["event_id"], site=site)

    def reply(self) -> Utterance:
        """The agent spoke without acting: answer after the reaction delay. The answer follows the latest
        scripted event already spoken (after a stop the user keeps it stopped, after a correction the user
        points back to it); otherwise the item's generic reply."""
        self.n_replies += 1
        spoken = [u.event_type for u in self.utterances if u.event_type not in (OPENING, REPLY, NUDGE)]
        text = (self.card.get("fallback_replies") or {}).get(spoken[-1] if spoken else "",
                                                             self.card["fallback_reply"])
        return self._schedule(f"reply{self.n_replies}", text, REPLY, self.clock.raw() + self.profile.reply_delay_s)

    def nudge(self) -> Utterance:
        """The one prompt of an ask item after a silent stall, voiced at once."""
        self.n_replies += 1
        return self._schedule(f"nudge{self.n_replies}", self.nudge_text, NUDGE, self.clock.raw())

    def mark_delivered(self, utt_ids: Sequence[str]) -> None:
        for u in self.utterances:
            if u.utt_id in utt_ids:
                u.delivered = True

    def unheard(self) -> list[Utterance]:
        """The user's utterances, started or scheduled, that the model has not received in full. Background
        speech is not the user's and is never waited for."""
        return [u for u in self.utterances if not u.delivered and u.voice is None]

    def pending_inputs(self) -> list[str]:
        return [u.utt_id for u in self.unheard()]

    def delivered(self, utt_id: str) -> bool:
        return any(u.utt_id == utt_id and u.delivered for u in self.utterances)


class QueuedSimulator(UserSimulator):
    """Schedule recording references immediately. Actual playback and delivery are reported by the link."""

    def __init__(self, *args, suppress_after=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.suppress_after = suppress_after
        self.opened = False
        self._queued_nudges = set()
        self.deliveries: dict[str, str] = {}

    def pending_inputs(self) -> list[str]:
        """Queued background speech also holds a finish until it has played out."""
        pending = [u.utt_id for u in self.utterances if not u.delivered]
        if not self.opened:
            pending.append("opening_remaining")
        return pending

    def _enqueue(self, field, ident, role, *, pause=0, at=0, event_type=None):
        background = role == BACKGROUND
        clip = self.library.reference(field, ident, background=background)
        u = Utterance(ident, "", event_type or role, at, clip, ident, "background" if background else None, 0)
        self.utterances.append(u)

        async def schedule_clip():
            check = getattr(self._env, "playback_check", None)
            schedule = At(at, role=role, pause_after_s=pause, before_start=check(ident) if check else None)
            receipt = await self.link.play(clip, schedule)
            what = "interjection" if background else role
            self.trace.log("policy", what=what + "_requested", event_id=ident, field=field,
                           receipt={"utt_id": receipt.utt_id, "queued": receipt.queued},
                           clip={"id": clip.file, "sha256": clip.sha256}, pause_after_s=pause)
            if self.deliveries.get(ident) == "sent":
                self.deliveries[ident] = "accepted" if receipt.queued else "rejected"
            if receipt.queued and role == NUDGE:
                self._queued_nudges.add(ident)
            if not receipt.queued:
                self._drop(u)

        self.tasks.append(asyncio.create_task(schedule_clip()))
        return u

    def start(self):
        self.trace.log("policy", what="opening_started")
        for i, segment in enumerate(self.card["opening"]):
            self.opening.append(self._enqueue(f"opening[{i}]", f"opening-{i + 1}", OPENING,
                                              pause=segment.get("pause_after", 0)))

    def fire(self, ev, at, site):
        if ev["type"] in self.suppress_after:
            self.tasks.append(asyncio.create_task(self.link.suppress(NUDGE)))
            self.trace.log("policy", what="nudge_suppressed", event_id=ev["event_id"])
        index = self.card["events"].index(ev)
        role = BACKGROUND if ev["type"] == BACKGROUND else INTERJECTION_ROLE
        self.deliveries[ev["event_id"]] = "sent"
        self._enqueue(f"events[{index}]", ev["event_id"], role, at=at, event_type=ev["type"])

    def nudge(self):
        ask = any(u.event_type == "ask" and u.delivered for u in self.utterances)
        field = "fallback_replies.ask" if ask else "nudge"
        group = "ask" if ask else "normal"
        prefix = f"nudge-{group}-"
        number = 1 + sum(ident.startswith(prefix) for ident in self._queued_nudges)
        try:
            return self._enqueue(field, prefix + str(number), NUDGE, at=self.clock.raw())
        except KeyError:
            self.trace.log("policy", what="nudge_unavailable", field=field)

    def mark_delivered(self, utt_ids):
        super().mark_delivered(utt_ids)
        for ident in utt_ids:
            if ident in self.deliveries:
                self.deliveries[ident] = "heard"
        for u in self.utterances:
            if u.utt_id in utt_ids:
                u.done.set()
                self._env.on_utterance_end(u.utt_id)
        if not self.opened and self.opening and all(u.delivered for u in self.opening):
            self.opened = True
            self.trace.log("policy", what="opening_complete")

    def first_chunk(self, ident: str, at: float) -> None:
        """Record actual transmission independently of the enqueue acknowledgement."""
        if ident not in self.deliveries:
            return
        clip = next(u.clip for u in self.utterances if u.utt_id == ident)
        self.trace.log("policy", what="interjection_sent", t=at, event_id=ident,
                       receipt={"utt_id": ident, "queued": True}, clip={"id": clip.file, "sha256": clip.sha256})

    def dropped(self, utt_id):
        if utt_id in self.deliveries:
            self.deliveries[utt_id] = "rejected"
        for u in self.utterances:
            if u.utt_id == utt_id:
                self._drop(u)
                break
