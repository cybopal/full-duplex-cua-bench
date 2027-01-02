"""Run the trials of a plan: order, attempts, retries, resumption and the stop rules.

Trials run one at a time, grouped by application (applications in order of first appearance in the plan).
Each attempt of an item works in ``trials/<item>/.attempt/``. A completed attempt is moved up into
``trials/<item>/``. Every attempt that ends without a result, whenever it failed, becomes
``trials/<item>/attempts/<n>/`` with what it wrote and a ``failure.json``::

    {"version": 1, "item_id": ..., "attempt": n, "outcome": "invalid" | "quota_exhausted",
     "kind": "infra" | "rate_limited" | "protocol" | "client_error" | "quota" | "budget",
     "stage": "setup" | "trial" | "close", "reasons": [message, ...],
     "traceback": [...],        # kind client_error
     "rate_limit": [{...}],     # kind rate_limited: the provider's details
     "recorded_utc": ...}

``stage`` says when the attempt failed: ``setup`` is before the trial clock started (such an attempt has no
trace), ``close`` while the session was closed after the trial.

Rules, by ``kind`` (:class:`duplexcua.runner.trial.TrialResult`):

* ``infra``, ``rate_limited``: the cause is outside the benchmark and the model. The item is tried again, until
  it has ``max_attempts`` failed attempts; after a failure of the model's session the next attempt waits
  (:func:`retry_wait_s`). For a protocol that declares
  ``TrialPolicy.rate_limit_stops_run`` a rate limit stops the run instead.
* ``protocol`` (the provider sent what its protocol does not allow) and ``client_error`` (the benchmark's own
  code failed): not tried again in the same invocation. A later ``--resume`` tries the item once more, within
  the same limit.
* ``quota``, ``budget`` (no credit or a rejected key; a limit of the run on cost or connection time): the run
  stops, no further item starts. The attempt is kept and does not count against ``max_attempts``; ``--resume`` continues with that item.
* An environment that cannot be reset stops the run with an error.
* ``--resume`` skips items that have a result and items that have used up their attempts.

The run directory also holds ``run.json`` (state, counts and limits of the last invocation, and what the run has
used so far), ``ledger.jsonl`` (cost and connection time, :mod:`duplexcua.runner.budget`) and ``run.lock`` (held
while the run is active).
"""
from __future__ import annotations

import asyncio
import datetime
import fcntl
import json
import os
import time
import shutil
import traceback
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence

from duplexcua.api import AgentSession, Environment, PlatformProfile, SessionError, TrialPolicy, VoiceRuntime
from duplexcua.audio.clips import ClipLibrary

from .budget import RunLimits, read_spent
from .plan import MAX_ATTEMPTS, order_by_app
from .trial import (BUDGET, CLIENT_ERROR, COMPLETED, INFRA, INVALID, QUOTA_EXHAUSTED, RATE_LIMITED, SETUP,
                    TRACEBACK_FRAMES, TRIAL, Runner, TrialResult)
from .voices import opening_texts

TRIALS_DIR, ATTEMPTS_DIR, WORK_DIR = "trials", "attempts", ".attempt"
FAILURE_FILE, TRACE_FILE, META_FILE = "failure.json", "trace.jsonl", "meta.json"
RUN_FILE, LEDGER_FILE, LOCK_FILE = "run.json", "ledger.jsonl", "run.lock"
FAILURE_VERSION = 1
REMOVED = "[removed]"

# States of an item in a run directory.
DONE, FAILED, PENDING = "completed", "failed", "pending"
# Exit statuses of a run.
EXIT_OK, EXIT_STOPPED, EXIT_CLIENT_ERRORS, EXIT_INTERRUPTED = 0, 3, 4, 130


class BatchError(RuntimeError):
    """The run cannot start or cannot go on (it is locked, or the environment failed)."""


class SuiteRuntime(Protocol):
    """What the batch driver needs from a suite: its platform profile and the environment of each item."""

    profile: PlatformProfile
    fatal: tuple[type[BaseException], ...]
    """Exceptions of ``environment(...).reset`` after which no further trial can run."""

    def apps(self, card: Mapping[str, Any]) -> tuple[str, ...]:
        """The applications an item uses; items are grouped by them and never share one at the same time."""

    def environment(self, card: Mapping[str, Any], policy: TrialPolicy) -> Environment:
        """A new environment for one attempt of ``card``. Its ``reset`` locks and restores the item's
        applications; its ``close`` releases them. ``policy``: the trial rules the attempt's session declares;
        the environment follows the ones that concern it (``screenshots``)."""

    async def restore(self, apps: Sequence[str]) -> None:
        """Restore the applications once more when the run is over."""


@dataclass
class BatchResult:
    """What one invocation did. ``stopped`` says why no further item was started, if that happened;
    ``limit_reached``: it was a limit of the run."""

    completed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)  # ended this invocation without a result
    skipped_done: list[str] = field(default_factory=list)
    skipped_exhausted: list[str] = field(default_factory=list)
    client_errors: list[str] = field(default_factory=list)
    protocol_errors: list[str] = field(default_factory=list)
    not_started: list[str] = field(default_factory=list)
    stopped: str | None = None
    limit_reached: bool = False
    attempts: int = 0

    @property
    def exit_code(self) -> int:
        if self.stopped:
            return EXIT_STOPPED
        return EXIT_CLIENT_ERRORS if self.client_errors or self.protocol_errors else EXIT_OK


@contextmanager
def run_lock(run_dir: str | os.PathLike[str]) -> Iterator[None]:
    """Hold the run directory for one invocation. Raises :class:`BatchError` when another one holds it."""
    path = Path(run_dir) / LOCK_FILE
    with open(path, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BatchError(f"another duplexcua run is using {run_dir}; wait for it or stop it first") from None
        yield


def attempt_dirs(trial_dir: Path) -> list[Path]:
    """The failed-attempt directories of an item, in attempt order."""
    root = trial_dir / ATTEMPTS_DIR
    if not root.is_dir():
        return []
    return sorted((d for d in root.iterdir() if d.is_dir() and d.name.isdecimal()), key=lambda d: int(d.name))


def read_failure(attempt_dir: Path) -> dict[str, Any]:
    try:
        return json.loads((attempt_dir / FAILURE_FILE).read_bytes())
    except (OSError, ValueError):
        return {}


def counted_attempts(trial_dir: Path) -> int:
    """The failed attempts that count against the attempt limit: all but those that found no access to the
    model (``quota_exhausted``), which say nothing about the item."""
    return sum(read_failure(d).get("outcome") != QUOTA_EXHAUSTED for d in attempt_dirs(trial_dir))


def pause(seconds: float) -> None:
    """Wait before the next attempt."""
    time.sleep(seconds)


RETRY_WAITS_S = (30.0, 120.0)  # before the second and before the third attempt
RETRY_WAIT_MAX_S = 600.0


def retry_wait_s(outcome: TrialResult, n_failed: int) -> float:
    """How long to wait before the next attempt of an item with ``n_failed`` failed attempts.

    A failure of the model's session (the provider closed it, refused it or limited the rate) is often the
    same a few seconds later, and a provider may hold repeated failed sessions against the account. The next
    attempt therefore waits, longer the second time, and at least as long as a rate limit asks for. A failure
    on this host (the environment, the macOS guard) is tried again at once: resetting takes its time anyway.
    """
    if not outcome.provider:
        return 0.0
    wait = RETRY_WAITS_S[min(n_failed, len(RETRY_WAITS_S)) - 1] if n_failed > 0 else 0.0
    asked = (outcome.rate_limit or {}).get("retry_after_s")
    if isinstance(asked, (int, float)) and asked > 0:
        wait = max(wait, float(asked))
    return min(wait, RETRY_WAIT_MAX_S)


def item_state(trial_dir: Path) -> tuple[str, int]:
    """``(state, number of failed attempts that count)`` of an item: ``completed`` when its trial directory
    holds a result, ``failed`` when it holds only failed attempts that count, else ``pending``."""
    n = counted_attempts(trial_dir)
    if (trial_dir / TRACE_FILE).is_file() and (trial_dir / META_FILE).is_file():
        return DONE, n
    return (FAILED if n else PENDING), n


def _trace_events(path: Path, kinds: tuple[str, ...]) -> list[dict[str, Any]]:
    out = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("kind") in kinds:
                    out.append(event)
    except OSError:
        pass
    return out


def _scrub(value: Any, secrets: Sequence[str]) -> Any:
    text = json.dumps(value, ensure_ascii=False)
    for secret in secrets:
        if secret:
            text = text.replace(json.dumps(secret, ensure_ascii=False)[1:-1], REMOVED)
    return json.loads(text)


def failure_record(item_id: str, attempt: int, result: TrialResult, work: Path, secrets: Sequence[str] = (),
                   frames: Sequence[str] | None = None) -> dict[str, Any]:
    """The ``failure.json`` of an attempt that ended without a result (module docstring). ``frames``: the
    traceback of an exception that the attempt's trace does not hold."""
    trace = work / TRACE_FILE
    record: dict[str, Any] = {"version": FAILURE_VERSION, "item_id": item_id, "attempt": attempt,
                              "outcome": result.outcome, "kind": result.kind, "stage": result.stage}
    if result.client_error:
        bug = next(iter(_trace_events(trace, ("x.runner.client_error",))), {})
        record["reasons"] = [bug.get("error") or result.error]
        record["traceback"] = list(bug.get("traceback") or frames or [])
    else:
        errors = [e["error"] for e in _trace_events(trace, ("infra_failure",)) if e.get("error")]
        record["reasons"] = errors or [result.error or f"trial ended {result.outcome}"]
    if result.kind == RATE_LIMITED:
        limits = [{k: v for k, v in e.items() if k not in ("t", "kind")}
                  for e in _trace_events(trace, ("x.runner.rate_limited",))]
        record["rate_limit"] = limits or [dict(result.rate_limit or {})]
    record["recorded_utc"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    return _scrub(record, secrets)


def _exception_result(exc: BaseException, stage: str = SETUP) -> TrialResult:
    """The outcome of an attempt that raised: a connection or server failure invalidates the attempt,
    anything else is a failure of the benchmark's own code."""
    try:
        import aiohttp

        network: tuple[type[BaseException], ...] = (aiohttp.ClientError,)
    except ImportError:  # pragma: no cover - aiohttp is a dependency
        network = ()
    error = f"{type(exc).__name__}: {exc}"
    infra = isinstance(exc, network + (ConnectionError, TimeoutError, json.JSONDecodeError))
    return TrialResult(INVALID, INVALID, error, INFRA if infra else CLIENT_ERROR, stage)


def _traceback(exc: BaseException) -> list[str]:
    if isinstance(exc, SessionError) and exc.details.get("engine_frames"):
        return exc.details["engine_frames"]
    source = exc.__cause__ or exc
    return [f"{os.path.basename(f.filename)}:{f.lineno} in {f.name}"
            for f in traceback.extract_tb(source.__traceback__)[-TRACEBACK_FRAMES:]]


def _promote(work: Path, trial_dir: Path) -> None:
    """Move a completed attempt's files up into the trial directory."""
    for entry in sorted(work.iterdir()):
        target = trial_dir / entry.name
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
        os.replace(entry, target)
    work.rmdir()


def _archive(work: Path, trial_dir: Path, record: Mapping[str, Any]) -> Path:
    """Keep a failed attempt as ``attempts/<n>/`` with its failure record."""
    target = trial_dir / ATTEMPTS_DIR / str(record["attempt"])
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(work, target)
    (target / FAILURE_FILE).write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


class Batch:
    """One invocation over a run directory.

    ``cards``: the card of every planned item. ``runtime``: the suite. ``session_factory``: a new, unstarted
    agent session per attempt. ``libraries``: the clip library directory of each item. ``meta``: provenance
    stored in every trial's ``meta.json``. ``profile``: the platform profile of the run (default: the suite's).
    ``limits``: limits on what the run directory may use in total. ``log``: where progress lines go.
    """

    def __init__(self, run_dir: str | os.PathLike[str], plan: Mapping[str, Any], cards: Mapping[str, Mapping[str, Any]],
                 *, runtime: SuiteRuntime, session_factory: Callable[[], AgentSession],
                 libraries: Mapping[str, str | os.PathLike[str]], effect_field_tiers: Mapping[str, Any] | None = None,
                 meta: Mapping[str, Any] | None = None, profile: PlatformProfile | None = None,
                 limits: RunLimits = RunLimits(), log: Callable[[str], None] = print,
                 credential_env: str | None = None, sleep: Callable[[float], None] | None = None) -> None:
        self.credential_env, self.sleep = credential_env, sleep or pause
        self.run_dir, self.plan, self.cards = Path(run_dir), plan, cards
        self.runtime, self.session_factory, self.libraries = runtime, session_factory, libraries
        self.effect_field_tiers, self.meta, self.log = effect_field_tiers, dict(meta or {}), log
        self.max_attempts = int(plan.get("max_attempts", MAX_ATTEMPTS))
        self.limits = limits
        profile = profile or runtime.profile
        if limits != RunLimits():
            profile = replace(profile, budget=replace(profile.budget, run_cap_usd=limits.max_cost_usd,
                                                      run_cap_conn_s=limits.max_connection_s))
        self.runner = Runner(profile)
        self.result = BatchResult()
        self._used_apps: list[str] = []

    # ------------------------------------------------------------------ one attempt
    def trial_dir(self, item_id: str) -> Path:
        return self.run_dir / TRIALS_DIR / item_id

    async def _attempt(self, item_id: str, work: Path) -> tuple[TrialResult, tuple[str, ...], list[str] | None]:
        """Run one attempt in ``work``; returns its result, the session's secrets and, for an exception of the
        setup, the traceback frames."""
        card = self.cards[item_id]
        voice_context = self.runtime.voice_context if isinstance(self.runtime, VoiceRuntime) else None
        session = self.session_factory() if voice_context is None else None
        key = self.credential_env or self.plan.get("model", {}).get("api_key_env")
        secrets = tuple(getattr(session, "secrets", lambda: ())() or ())
        if voice_context is not None and key and os.environ.get(key):
            secrets = (os.environ[key],)
        try:
            if voice_context is not None:
                async with voice_context(self.session_factory, item_id, self.libraries[item_id], work) as (link, library):
                    env = self.runtime.environment(card, link.info.policy)
                    result = await self.runner.run_trial(
                        card, voice_link=link, env=env, library=library, out_dir=work,
                        effect_field_tiers=self.effect_field_tiers, ledger=self.run_dir / LEDGER_FILE, meta=self.meta)
                    return result, secrets, result.engine_frames
            library = ClipLibrary(self.libraries[item_id], opening_texts(card))
            env = self.runtime.environment(card, session.info.policy)
            result = await self.runner.run_trial(
                card, session=session, env=env, library=library, out_dir=work,
                effect_field_tiers=self.effect_field_tiers, ledger=self.run_dir / LEDGER_FILE, meta=self.meta)
            return result, tuple(getattr(session, "secrets", lambda: ())() or secrets), None
        except self.runtime.fatal:
            raise
        except Exception as exc:
            stage = TRIAL if (work / TRACE_FILE).is_file() else SETUP
            if voice_context is not None and isinstance(exc, SessionError) and exc.kind == "infra":
                return TrialResult(INVALID, INVALID, str(exc), INFRA, stage), secrets, _traceback(exc)
            return (_exception_result(exc, stage), tuple(getattr(session, "secrets", lambda: ())() or secrets),
                    _traceback(exc))

    def _run_attempt(self, item_id: str) -> TrialResult:
        """One attempt of an item, filed as a result or as a failed attempt."""
        trial_dir = self.trial_dir(item_id)
        work = trial_dir / WORK_DIR
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        for app in self.runtime.apps(self.cards[item_id]):
            if app not in self._used_apps:
                self._used_apps.append(app)
        self.result.attempts += 1
        result, secrets, frames = asyncio.run(self._attempt(item_id, work))
        if result.outcome == COMPLETED:
            _promote(work, trial_dir)
        else:
            number = max([int(d.name) for d in attempt_dirs(trial_dir)], default=0) + 1
            _archive(work, trial_dir, failure_record(item_id, number, result, work, secrets, frames))
        return result

    # ------------------------------------------------------------------ the run
    def run(self, resume: bool = False) -> BatchResult:
        """Run every planned item that still needs a trial. Raises :class:`BatchError` when the environment
        fails for good; ``KeyboardInterrupt`` passes through after the state was recorded."""
        result, log = self.result, self.log
        apps = {i: ",".join(self.runtime.apps(self.cards[i])) for i in self.plan["item_ids"]}
        order = order_by_app(self.plan["item_ids"], apps)
        self._write_state("running")
        try:
            for position, item_id in enumerate(order, 1):
                state, n_failed = item_state(self.trial_dir(item_id))
                label = f"[{position}/{len(order)}] {item_id}"
                if state == DONE:
                    result.skipped_done.append(item_id)
                    log(f"{label}: has a result, skipped")
                    continue
                if resume and state == FAILED and n_failed >= self.max_attempts:
                    result.skipped_exhausted.append(item_id)
                    log(f"{label}: failed {n_failed} times, skipped (the limit is {self.max_attempts} attempts)")
                    continue
                if self._run_item(item_id, label):
                    result.not_started = [i for i in order[position:] if item_state(self.trial_dir(i))[0] != DONE]
                    break
        except self.runtime.fatal as exc:
            self._write_state("failed", error=str(exc))
            raise BatchError(f"the environment could not be prepared: {exc}") from exc
        except KeyboardInterrupt:
            self._write_state("interrupted")
            raise
        self._restore()
        self._write_state("stopped" if result.stopped else "finished")
        return result

    def _run_item(self, item_id: str, label: str) -> bool:
        """Attempt an item until it has a result or may not be tried again. True: the run must stop."""
        result, log = self.result, self.log
        while True:
            log(f"{label}: running")
            outcome = self._run_attempt(item_id)
            if outcome.outcome == COMPLETED:
                result.completed.append(item_id)
                log(f"{label}: completed ({outcome.reason}); so far {read_spent(self.run_dir / LEDGER_FILE)}")
                return False
            if outcome.stop_run:
                what = {RATE_LIMITED: "the provider limited the rate",
                        BUDGET: "a limit of the run is reached"}.get(outcome.kind, "no access to the model")
                result.limit_reached = outcome.kind == BUDGET
                result.stopped = f"{item_id}: {outcome.error or outcome.outcome}"
                log(f"{label}: {what}, the run stops here: {outcome.error or ''}".rstrip(": "))
                return True
            n_failed = counted_attempts(self.trial_dir(item_id))
            if not outcome.retry:
                (result.client_errors if outcome.client_error else result.protocol_errors).append(item_id)
                result.failed.append(item_id)
                what = "internal error" if outcome.client_error else "the provider broke the protocol"
                log(f"{label}: {what}, not tried again: {outcome.error}")
                return False
            if n_failed >= self.max_attempts:
                result.failed.append(item_id)
                log(f"{label}: no result after {n_failed} attempts: {outcome.error}")
                return False
            wait = retry_wait_s(outcome, n_failed)
            log(f"{label}: attempt {n_failed} of {self.max_attempts} gave no result ({outcome.error}), "
                + (f"trying again in {wait:g} s" if wait else "trying again"))
            if wait:
                self.sleep(wait)

    def _restore(self) -> None:
        """Restore the applications this invocation used, so the deployment is left in its seeded state."""
        if not self._used_apps:
            return
        try:
            asyncio.run(self.runtime.restore(self._used_apps))
        except self.runtime.fatal as exc:
            self.log(f"warning: the applications could not be restored after the run: {exc}")

    def _write_state(self, state: str, **extra: Any) -> None:
        r = self.result
        record = {"version": 1, "state": state, "stopped": r.stopped, "attempts": r.attempts,
                  "completed": r.completed, "failed": r.failed, "client_errors": r.client_errors,
                  "protocol_errors": r.protocol_errors,
                  "skipped_done": len(r.skipped_done), "skipped_exhausted": r.skipped_exhausted,
                  "not_started": r.not_started, "limits": asdict(self.limits),
                  "used": asdict(read_spent(self.run_dir / LEDGER_FILE)), "pid": os.getpid(),
                  "updated_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                  **extra}
        path = self.run_dir / RUN_FILE
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, path)


def run_status(run_dir: str | os.PathLike[str], item_ids: Sequence[str]) -> dict[str, list[str]]:
    """The planned items by state: ``completed``, ``failed`` (failed attempts only), ``pending``."""
    out: dict[str, list[str]] = {DONE: [], FAILED: [], PENDING: []}
    for item_id in item_ids:
        out[item_state(Path(run_dir) / TRIALS_DIR / item_id)[0]].append(item_id)
    return out
