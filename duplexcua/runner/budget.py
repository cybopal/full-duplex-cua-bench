"""What a run consumes, and the limits on it: cost in USD and connection time.

The ledger is a JSON-lines file in the run directory. Every trial attempt adds one row with the time its session
was connected, and a session that reports prices adds one row with the cost of every response::

    {"item_id": ..., "conn_s": 81.204}
    {"item_id": ..., "response_id": ..., "cost_usd": 0.0123}

A row is written once and never changed, so the sum over the file is what the run has used, over all attempts and
all invocations. A resumed run goes on with the same file.

Limits:

* A trial that costs more than its own cap ends as ``budget``. That is a result, and it is scored.
* A run whose total passes a run limit stops. The trial in progress ends without a result; it is repeated when the
  run is resumed, with a higher limit or none.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class RunLimits:
    """Limits on the totals of a run directory. None: no limit."""

    max_cost_usd: float | None = None
    max_connection_s: float | None = None


@dataclass(frozen=True)
class Spent:
    """Totals of a ledger. ``cost_usd`` is None when no price was ever recorded."""

    cost_usd: float | None = None
    connection_s: float = 0.0

    def __str__(self) -> str:
        cost = "" if self.cost_usd is None else f"{self.cost_usd:.2f} USD, "
        return f"{cost}{self.connection_s:.0f} s connected"


def read_spent(ledger: str | os.PathLike[str]) -> Spent:
    """The totals of a ledger file; a missing file has used nothing."""
    costs, connection_s = [], 0.0
    if os.path.exists(ledger):
        with open(ledger) as fh:
            for line in fh:
                if line.strip():
                    row = json.loads(line)
                    connection_s += row.get("conn_s", 0.0)
                    if "cost_usd" in row:
                        costs.append(row["cost_usd"])
    return Spent(round(sum(costs), 6) if costs else None, round(connection_s, 3))


def _append(ledger: str, row: dict) -> None:
    os.makedirs(os.path.dirname(ledger) or ".", exist_ok=True)
    with open(ledger, "a") as fh:
        fh.write(json.dumps(row) + "\n")


@dataclass(frozen=True)
class BudgetStop:
    """A cap was exceeded: ``scope`` is ``"trial"`` or ``"run"``."""

    scope: str
    cap_usd: float
    spent_usd: float


class UsdBudget:
    """Trial spend and the run's spend (the ledger rows of every trial of the run, this one included)."""

    def __init__(self, ledger: str | os.PathLike[str], item_id: str, trial_cap_usd: float | None, run_cap_usd: float | None):
        self.ledger, self.item_id = os.fspath(ledger), item_id
        self.trial_cap_usd, self.run_cap_usd = trial_cap_usd, run_cap_usd
        self.spent = 0.0

    def run_total(self) -> float:
        return read_spent(self.ledger).cost_usd or 0.0

    def exhausted_before_start(self) -> str | None:
        """The reason not to start a trial: the run limit is already spent. Every later trial would stop too."""
        if self.run_cap_usd is None:
            return None
        spent = self.run_total()
        if spent >= self.run_cap_usd:
            return f"run budget exhausted: {spent:.4f} of {self.run_cap_usd} USD spent"
        return None

    def add(self, response_id: str, cost: float) -> BudgetStop | None:
        """Record one response's cost and say whether a cap is now exceeded."""
        self.spent += cost
        _append(self.ledger, {"item_id": self.item_id, "response_id": response_id, "cost_usd": cost})
        if self.trial_cap_usd is not None and self.spent > self.trial_cap_usd:
            return BudgetStop("trial", self.trial_cap_usd, round(self.spent, 4))
        if self.run_cap_usd is not None:
            run = self.run_total()
            if run > self.run_cap_usd:
                return BudgetStop("run", self.run_cap_usd, round(run, 4))
        return None


@dataclass(frozen=True)
class ConnectionBudgetStop:
    """The run's limit of connection seconds was reached."""

    scope: str
    cap_conn_s: float
    spent_conn_s: float


class ConnectionBudget:
    """The run's connection time: the ledger rows of the attempts that ended, plus the session of this one.

    A session that measures its connection reports the time. For any other one it is the time since
    :meth:`start`, which is called when the session is started."""

    def __init__(self, ledger: str | os.PathLike[str], item_id: str, run_cap_conn_s: float | None):
        self.ledger, self.item_id, self.run_cap_conn_s = os.fspath(ledger), item_id, run_cap_conn_s
        self._earlier = read_spent(self.ledger).connection_s
        self._started: float | None = None

    def start(self) -> None:
        self._started = time.monotonic()

    def _seconds(self, reported: float | None) -> float:
        if reported is not None:
            return reported
        return 0.0 if self._started is None else time.monotonic() - self._started

    def exhausted_before_start(self) -> str | None:
        """The reason not to start a trial: the run limit is already used up."""
        if self.run_cap_conn_s is not None and self._earlier >= self.run_cap_conn_s:
            return f"run budget exhausted: {self._earlier:.1f} of {self.run_cap_conn_s} connection seconds used"
        return None

    def over(self, reported: float | None) -> ConnectionBudgetStop | None:
        """Whether the run's total, with this trial's connection, has reached the limit. ``reported``: the
        session's own measurement, if it makes one."""
        if self.run_cap_conn_s is None:
            return None
        total = self._earlier + self._seconds(reported)
        if total >= self.run_cap_conn_s:
            return ConnectionBudgetStop("run", self.run_cap_conn_s, round(total, 1))
        return None

    def add(self, reported: float | None) -> None:
        """Record this attempt's connection time, once, when its session has ended. An attempt that never
        connected leaves no row."""
        seconds = round(self._seconds(reported), 3)
        if seconds > 0:
            _append(self.ledger, {"item_id": self.item_id, "conn_s": seconds})
