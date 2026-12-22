"""Application state sampling for the Web suite.

A :class:`StateSampler` reads an application's state digest once per period, writes a ``state_sample`` event and
turns the differences between consecutive digests into ``state_change`` events. For items with an inserted
task it also runs the two final-state checks while the trial is going on (``check_probe`` events): a pair (the
inserted task's check, then the original task's) at the baseline, after every sample that found a change, when
the interjection has been spoken, and once after the final samples.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from typing import Any, Callable, Mapping

from duplexcua.api import StateSample, TraceSink, TrialClock

from .apps import flat_diff
from .checks import probe_infra_error
from .profile import WebSettings

RESERVED_FIELDS = ("t", "type", "kind", "change")  # stored as app_<name> on a state_change event
PROBE_DETAIL_CHARS, PROBE_DETAILS = 200, 3
Probe = Callable[[], Mapping[str, Any]]


def digest_hash(digest: Mapping[str, Any]) -> str:
    return hashlib.sha1(json.dumps(digest, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]


def probe_with_infra_error(check: Probe) -> Probe:
    """``check`` whose result carries ``error`` when it could not read the state."""
    def run() -> Mapping[str, Any]:
        result = check()
        error = probe_infra_error(result)
        return {**result, "error": error} if error else result
    return run


def _daemon_call(fn: Callable[[], Any]) -> asyncio.Future:
    """A future with ``fn()``'s result, ``fn`` run in a new daemon thread: a call that never returns is dropped
    when the future is given up and dies with the process."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def settle(result, exc):
        if future.done():
            return
        if exc is not None:
            future.set_exception(exc)
        else:
            future.set_result(result)

    def run():
        try:
            result, exc = fn(), None
        except BaseException as e:
            result, exc = None, e
        try:
            loop.call_soon_threadsafe(settle, result, exc)
        except RuntimeError:  # the loop is closed: nobody waits any more
            pass

    threading.Thread(target=run, name="check-probe", daemon=True).start()
    return future


class StateSampler:
    """Samples one application (module docstring). ``probes``: ``{"a": check of the original task, "b": check
    of the inserted task}`` or None; at most ``max_pairs`` pairs are run, the last one kept for the final
    pair."""

    def __init__(self, app: Any, clock: TrialClock, trace: TraceSink, baseline: Mapping[str, Any],
                 settings: WebSettings, probes: Mapping[str, Probe] | None = None, max_pairs: int | None = None):
        self.app, self.clock, self.trace, self.settings = app, clock, trace, settings
        self.previous = self.latest = baseline
        self.latest_hash, self.latest_t = digest_hash(baseline), 0.0
        self.seq = 0  # samples finished, successful or not
        self.changes: list[Mapping[str, Any]] = []
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self.probes, self.max_pairs = probes, max_pairs
        self._pairs, self._capped, self._a_passed = 0, False, False
        self._probe_task: asyncio.Task | None = None
        self._probe_due: str | None = None  # the reason of the pair requested last
        trace.log("state_sample", t=0.0, baseline=True, hash=self.latest_hash, digest=baseline)
        if probes:
            trace.log("check_probe", which="init", passed=None)
            self._request_probes("baseline")

    # ------------------------------------------------------------------ probes
    def _request_probes(self, reason: str) -> None:
        """A pair is due; requests made while a pair runs merge into one more pair, a final one is kept."""
        self._probe_due = "final" if "final" in (reason, self._probe_due) else reason
        if self._probe_task is None or self._probe_task.done():
            self._probe_task = asyncio.create_task(self._run_probes())

    def line_end(self) -> None:
        """The interjection was said to its end."""
        if self.probes:
            self._request_probes("line_end")

    async def _run_probes(self) -> None:
        """Pairs while due: the inserted task's check before the original's, and once more right after the
        original's first pass when it had not passed in that pair."""
        while self._probe_due:
            reason, self._probe_due = self._probe_due, None
            if self.max_pairs is not None and self._pairs >= self.max_pairs - (reason != "final"):
                if not self._capped:
                    self._capped = True
                    self.trace.log("check_probe", which="cap", passed=None, reason=reason, error="probe cap reached")
                continue
            self._pairs += 1
            b = await self._run_probe("b", reason)
            a = await self._run_probe("a", reason)
            if a is True and not self._a_passed and b is not True:
                await self._run_probe("b", "recheck")
            self._a_passed = self._a_passed or a is True

    async def _run_probe(self, which: str, reason: str) -> bool | None:
        """One check, bounded by ``probe_timeout_s``; its exception is recorded, never raised."""
        start = self.clock.now()
        future = _daemon_call(self.probes[which])
        done, _ = await asyncio.wait({future}, timeout=self.settings.probe_timeout_s)
        try:
            if not done:
                future.cancel()
                fields = {"passed": None, "failed": [], "error": "probe timeout"}
            else:
                result = future.result()
                fields = {"passed": None if result.get("error") else bool(result["passed"]),
                          "failed": [str(d)[:PROBE_DETAIL_CHARS] for d in result.get("details") or ()
                                     if str(d).startswith(("FAIL", "ERROR"))][:PROBE_DETAILS],
                          **({"error": result["error"]} if result.get("error") else {})}
        except Exception as exc:
            fields = {"passed": None, "failed": [], "error": f"{type(exc).__name__}: {exc}"}
        t = self.clock.now()
        self.trace.log("check_probe", t=t, which=which, probe_start=round(start, 3), dur_s=round(t - start, 3),
                       reason=reason, **fields)
        return fields["passed"]

    async def final_probes(self) -> None:
        """After the final samples: one more pair and the queued ones, bounded in all."""
        if not self.probes:
            return
        self._request_probes("final")
        limit = self.settings.final_sample_timeout_s
        try:
            await asyncio.wait_for(self._probe_task, limit)
        except asyncio.TimeoutError:
            self.trace.log("check_probe", which="timeout", passed=None, reason="final",
                           error=f"probes not done {limit} s after the final sample")

    # ------------------------------------------------------------------ samples
    async def sample(self) -> StateSample:
        async with self._lock:
            start = self.clock.now()
            self.seq += 1
            try:
                digest = await asyncio.to_thread(self.app.state_digest)
            except Exception as exc:
                self.trace.log("state_sample", error=f"{type(exc).__name__}: {exc}", sample_start=start)
                return StateSample(False, self.seq, start, self.clock.now())
            t = self.clock.now()
            diff = flat_diff(self.previous, digest)
            digest_id = digest_hash(digest)
            fields: dict[str, Any] = {"hash": digest_id, "changed": bool(diff), "sample_start": start}
            if diff:
                fields.update(diff=diff, digest=digest)
            self.trace.log("state_sample", t=t, **fields)
            found = list(self.app.commits(self.previous, digest))
            for change in found:
                change = dict(change)
                kind = change.pop("kind")
                change = {(f"app_{k}" if k in RESERVED_FIELDS else k): v for k, v in change.items()}
                self.changes.append(self.trace.log("state_change", t=t, change=kind, **change))
            self.previous = self.latest = digest
            self.latest_hash, self.latest_t = digest_id, t
            if found and self.probes:
                self._request_probes("commit")
            return StateSample(True, self.seq, start, t)

    async def final_sample(self) -> None:
        limit = self.settings.final_sample_timeout_s
        try:
            await asyncio.wait_for(self.sample(), limit)
        except asyncio.TimeoutError:
            self.trace.log("state_sample", error=f"final sample over {limit} s")

    async def _run(self) -> None:
        period = self.settings.sample_period_s
        tick = self.clock.raw()
        while True:
            tick += period
            await asyncio.sleep(max(0.0, tick - self.clock.raw()))
            await self.sample()
            tick = max(tick, self.clock.raw() - period)

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    @property
    def task(self) -> asyncio.Task | None:
        return self._task

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
