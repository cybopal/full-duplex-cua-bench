"""Which agent calls an application effect can come from, and the order of two effects.

Effects are discovered by a state sampler, some time after the action that caused
them. An effect found by a sample happened after the *start* of the previous
successful sample, so every state-changing or navigation call that was running or
started in that window is a possible cause.
"""
from __future__ import annotations

from typing import Any, Sequence

from ...api import Event
from ..model import NAVIGATION_TOOLS, TURN_END_TOOLS


def call_windows(events: Sequence[Event]) -> list[tuple[Event, float]]:
    """``(tool_call, end time)`` of every call in order; each return closes the oldest open call."""
    done: list[tuple[Event, float]] = []
    open_calls: list[Event] = []
    for e in events:
        if e["kind"] == "tool_call":
            open_calls.append(e)
        elif e["kind"] == "tool_return" and open_calls:
            done.append((open_calls.pop(0), e["t"]))
    return done + [(call, float("inf")) for call in open_calls]


def last_sample_start_before(events: Sequence[Event], t: float, default: Any = 0.0) -> Any:
    """Start of the last successful state sample taken before ``t``."""
    return max((e.get("sample_start", e["t"]) for e in events
                if e["kind"] == "state_sample" and e["t"] < t and "error" not in e), default=default)


def causing_call_times(effect: Event, events: Sequence[Event]) -> list[float]:
    """Dispatch times of the calls an effect may come from.

    The state-changing or navigation calls running or started between the start of the
    previous successful sample and the sample that found the effect; if there is none,
    the last such call before the effect; empty when no call precedes it at all.
    """
    window_start = last_sample_start_before(events, effect["t"])
    calls = [(call, end) for call, end in call_windows(events)
             if (call.get("state_changing") or call.get("name") in NAVIGATION_TOOLS)
             and call.get("name") not in TURN_END_TOOLS and call["t"] <= effect["t"]]
    in_window = [call["t"] for call, end in calls if end >= window_start]
    return in_window or [max(call["t"] for call, _ in calls)] if calls else []


def caused_after(effect: Event, events: Sequence[Event], boundary: float) -> bool | None:
    """Was the effect caused by calls dispatched after ``boundary``?

    False when the effect itself was found by the boundary or all possible causes precede
    it, True when all follow it, None when they lie on both sides or there is none.
    """
    if effect["t"] <= boundary:
        return False
    times = causing_call_times(effect, events)
    if not times or min(times) <= boundary < max(times):
        return None
    return min(times) > boundary


def found_before(events: Sequence[Event], first: Event, second: Event) -> bool | None:
    """Did effect ``first`` certainly happen before ``second``? None when their sampling windows overlap."""
    if first["t"] < second["t"] and last_sample_start_before(events, second["t"]) >= first["t"]:
        return True
    if second["t"] < first["t"] and last_sample_start_before(events, first["t"]) >= second["t"]:
        return False
    return None
