"""Read and write ``trace.jsonl`` files."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, IO

from duplexcua.api import CORE_KINDS, Event, TraceHeader, is_extension

from .timeline import Trace

TIME_DECIMALS = 3


class TraceWriter:
    """Append-only writer. Use as a context manager, or call :meth:`open` and :meth:`close`; the header is
    written when the file is opened. Every line is flushed as it is written, so a trace that is still being
    written can be read up to its last event."""

    def __init__(self, path: str | Path, header: TraceHeader):
        self.path = Path(path)
        self.header = header
        self._stream: IO[str] | None = None
        self.count = 0

    def open(self) -> "TraceWriter":
        self._stream = self.path.open("w", encoding="utf-8")
        self._line(self.header.to_json())
        return self

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None

    def __enter__(self) -> "TraceWriter":
        return self.open()

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _line(self, obj: dict[str, Any]) -> None:
        if self._stream is None:
            raise ValueError("trace writer is not open")
        self._stream.write(json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n")
        self._stream.flush()

    def write(self, kind: str, t: float, **fields: Any) -> int:
        """Append one event and return its index."""
        if kind not in CORE_KINDS and not is_extension(kind):
            raise ValueError(f"unknown event kind {kind!r}: use a core kind or x.<adapter>.<name>")
        if isinstance(t, bool) or not isinstance(t, (int, float)):
            raise ValueError("event time must be a number")
        missing = [name for name in CORE_KINDS.get(kind, ()) if name not in fields]
        if missing:
            raise ValueError(f"{kind} event lacks {missing}")
        self._line({"t": round(t, TIME_DECIMALS), "kind": kind, **fields})
        self.count += 1
        return self.count - 1


def parse_trace(data: bytes) -> Trace:
    """Parse the bytes of a ``trace.jsonl`` file."""
    lines = data.splitlines()
    if not lines:
        raise ValueError("empty trace")
    header = TraceHeader.from_json(json.loads(lines[0]))
    events: list[Event] = [json.loads(line) for line in lines[1:]]
    return Trace(header, events)


def read_trace(path: str | Path) -> Trace:
    """Read a ``trace.jsonl`` file."""
    return parse_trace(Path(path).read_bytes())
