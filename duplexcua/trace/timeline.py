"""A trace in memory."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator, Sequence

from duplexcua.api import Event, TraceHeader


@dataclass
class Trace:
    """A parsed trace: the header and the events in file order."""

    header: TraceHeader
    events: list[Event] = field(default_factory=list)

    def of(self, kind: str) -> list[Event]:
        """Events of one kind, in trace order."""
        return [e for e in self.events if e["kind"] == kind]

    def indexed(self, kind: str) -> Iterator[tuple[int, Event]]:
        """``(index, event)`` for the events of one kind."""
        return ((i, e) for i, e in enumerate(self.events) if e["kind"] == kind)

    def has(self, capability: str) -> bool:
        return capability in self.header.capabilities


def of(events: Sequence[Event], kind: str) -> list[Event]:
    """Events of one kind from a plain event list."""
    return [e for e in events if e["kind"] == kind]
