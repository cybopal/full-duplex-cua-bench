"""Response gates: when the benchmark asks a model to continue after tool results.

Only sessions with ``continuation="explicit"`` are asked; the others continue by themselves.
"""
from __future__ import annotations

from typing import Protocol

from .events import Activity


class ResponseGate(Protocol):
    def should_request(self, activity: Activity) -> bool:
        """Whether to call ``request_response()`` now."""


class IdleGate:
    """Request the next response when tool results are waiting for one and nothing else is going on: no
    response is active or requested, every tool call issued so far has been answered, and the user is not
    speaking (the server answers the user's turn itself)."""

    def should_request(self, activity: Activity) -> bool:
        return (activity.continuation_pending and not activity.response_active
                and not activity.response_requested and activity.calls_open == 0 and not activity.user_speaking)


class BatchGate:
    """Continue after all calls are answered, even with a queued user clip."""

    def should_request(self, activity: Activity) -> bool:
        return (activity.continuation_pending and not activity.response_active
                and not activity.response_requested and not activity.calls_open)


class BatchAckGate(BatchGate):
    """Wait for all tool deliveries and foreground input before asking for the next response."""

    def should_request(self, activity: Activity) -> bool:
        return super().should_request(activity) and not activity.input_pending


GATES = {"idle": IdleGate, "batch": BatchGate, "batch_ack": BatchAckGate}


def response_gate(name: str) -> ResponseGate:
    try:
        return GATES[name]()
    except KeyError:
        raise ValueError(f"unknown response gate {name!r}; known: {', '.join(sorted(GATES))}") from None
