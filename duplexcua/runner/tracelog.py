"""The trial's trace log: writes Trace v1 events as they happen and keeps them in memory."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from duplexcua.api import TraceHeader
from duplexcua.trace import TraceWriter


class Clock:
    """The trial clock: monotonic seconds since :meth:`start`. ``now()`` is rounded to milliseconds."""

    def __init__(self) -> None:
        self.t0: float | None = None

    def start(self) -> None:
        self.t0 = time.monotonic()

    def now(self) -> float:
        return round(time.monotonic() - self.t0, 3)

    def raw(self) -> float:
        return time.monotonic() - self.t0


class TraceLog:
    """Append-only event log of one trial. Every event gets the current trial time unless one is given."""

    def __init__(self, path: str | Path, header: TraceHeader, clock: Clock):
        self.path, self.header, self.clock = Path(path), header, clock
        self.events: list[dict[str, Any]] = []
        self._writer = TraceWriter(self.path, header).open()

    def log(self, kind: str, t: float | None = None, **fields: Any) -> dict[str, Any]:
        t = self.clock.now() if t is None else round(t, 3)
        self._writer.write(kind, t, **fields)
        event = {"t": t, "kind": kind, **fields}
        self.events.append(event)
        return event

    def close(self) -> None:
        self._writer.close()

    def rewrite(self, events: list[dict[str, Any]]) -> None:
        """Replace the file's events with ``events`` (the same events, annotated)."""
        temporary = self.path.with_suffix(".jsonl.tmp")
        with TraceWriter(temporary, self.header) as writer:
            for event in events:
                writer.write(event["kind"], event["t"], **{k: v for k, v in event.items() if k not in ("t", "kind")})
        temporary.replace(self.path)
        self.events = events
