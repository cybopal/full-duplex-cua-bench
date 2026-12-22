"""What the application modules remember during one trial.

Reading an application's state needs things that live longer than one call: a client with its login session or
access token, a database connection, a thread pool, a table of ids read once, the memory ``commits`` keeps
between two digests. All of it belongs to one trial: resetting the application restores its database, which ends
every session, re-issues tokens and may hand out the same new ids again. So an application module keeps none of
it in a module variable. It declares each such value with :func:`per_trial`::

    _api = per_trial("notes", lambda: Client(base_url=BASE_URL))

    def state_digest():
        return _api().get("/notes")

``_api()`` is the value of the application's current trial, made by the factory on first use. The environment
opens a trial for its application after the reset (:func:`open_trial`) and closes it when it closes
(:func:`close_trial`); values of an earlier trial are never seen again. Without an open trial (a tool or a test
that calls an application module directly) the values live until the next trial of that application opens, which
is what a module variable gave a process that ran one trial.

The table of open trials below is the only state here; it holds nothing once every environment is closed.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Generic, TypeVar

T = TypeVar("T")


class PerTrial(Generic[T]):
    """A value an application module keeps for one trial; call it to get the current trial's."""

    def __init__(self, app: str, factory: Callable[[], T], close: Callable[[T], Any] | None = None) -> None:
        self.app, self.factory, self.close = app, factory, close

    def __call__(self) -> T:
        return current(self.app).get(self)


def per_trial(app: str, factory: Callable[[], T], close: Callable[[T], Any] | None = None) -> PerTrial[T]:
    """Declare a per-trial value of application ``app``. ``factory`` makes it on first use in a trial; it should
    not contact the application (a client signs in with its first request). ``close`` releases it when the
    trial closes."""
    return PerTrial(app, factory, close)


class TrialState:
    """The per-trial values of one application during one trial."""

    def __init__(self, app: str) -> None:
        self.app = app
        self._values: dict[PerTrial, Any] = {}
        self._lock = threading.RLock()  # values are first used from the pool threads of a digest

    def get(self, slot: PerTrial[T]) -> T:
        with self._lock:
            if slot not in self._values:
                self._values[slot] = slot.factory()
            return self._values[slot]

    def close(self) -> None:
        """Release every value; errors while releasing are ignored."""
        with self._lock:
            values, self._values = self._values, {}
        for slot, value in reversed(list(values.items())):
            if slot.close is not None:
                try:
                    slot.close(value)
                except Exception:
                    pass


_open: dict[str, TrialState] = {}  # application -> the state of its current trial
_open_lock = threading.Lock()


def current(app: str) -> TrialState:
    """The state of the application's current trial; one is started when none is open."""
    with _open_lock:
        state = _open.get(app)
        if state is None:
            state = _open[app] = TrialState(app)
        return state


def open_trial(app: str) -> TrialState:
    """Start a trial of ``app`` with nothing remembered. Call after the application was reset."""
    state = TrialState(app)
    with _open_lock:
        previous, _open[app] = _open.get(app), state
    if previous is not None:
        previous.close()
    return state


def close_trial(state: TrialState) -> None:
    """End a trial: release its values and forget them."""
    with _open_lock:
        if _open.get(state.app) is state:
            del _open[state.app]
    state.close()


def shutdown_pool(pool: Any) -> None:
    """``close`` of a per-trial thread pool: jobs that have not started are dropped, running ones are not
    waited for."""
    pool.shutdown(wait=False, cancel_futures=True)
