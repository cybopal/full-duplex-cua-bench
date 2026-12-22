"""Trace v1 event vocabulary.

A trace is the single timeline of one trial. Line 1 of ``trace.jsonl`` is the
header; every later line is one event with ``t`` (seconds since the trial's
``t0`` on the runner's monotonic clock) and ``kind``. Events are referred to by
their *index*: the zero-based position among the event lines, header excluded.

Core kinds are the only events scoring reads. Adapters may add diagnostic
events named ``x.<adapter>.<name>``; they keep their place in the trace (and
therefore count for event indices) but carry no meaning for scoring.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

TRACE_VERSION = 1
HEADER_KIND = "trace_header"

# Trace-level facts an adapter declares in the header.
CAP_INPUT_RECEIPTS = "input_receipts"  # the adapter marks when user speech reached the model (``received``)
CAP_PLAYBACK = "playback"              # agent audio playback is logged (agent_audio_start / agent_audio_end)
CAPABILITIES = frozenset({CAP_INPUT_RECEIPTS, CAP_PLAYBACK})

# kind -> fields every event of that kind must carry (besides ``t`` and ``kind``).
CORE_KINDS: Mapping[str, tuple[str, ...]] = {
    "utterance_start": ("utt_id",),
    "utterance_end": ("utt_id",),
    "utterance_available": ("utt_id",),
    "audio_delivered": ("unit",),
    "tool_call": ("name",),
    "tool_return": ("name",),
    "observation": ("file",),
    "state_sample": (),
    "state_change": ("change",),
    "check_probe": ("which",),
    "trigger_evaluated": ("event_id",),
    "trigger_candidate": ("event_id",),
    "trigger_fired": ("event_id",),
    "trigger_missed": ("event_id",),
    "vad_speech_started": (),
    "vad_speech_stopped": (),
    "input_transcript": (),
    "input_received": (),
    "response_start": ("response_id",),
    "response_end": ("response_id",),
    "agent_audio_start": (),
    "agent_audio_end": (),
    "agent_speech": (),
    "agent_speech_played": (),
    "policy": ("what",),
    "stuck": (),
    "parse_error": (),
    "error": (),
    "infra_failure": (),
    "episode_end": ("reason",),
    "clock_anchor": ("clock",),
}

# kind -> values of ``stage``. A runner that sees one step at several points of its pipeline writes one event
# per point and names the point in ``stage``; an event without ``stage`` describes the step as a whole.
STAGES: Mapping[str, frozenset[str]] = {
    "utterance_start": frozenset({"queued", "clip", "first_chunk", "voice"}),
    "utterance_end": frozenset({"sent", "background_sent"}),
    "tool_call": frozenset({"requested", "issued", "dispatched", "executor", "guest"}),
    "tool_return": frozenset({"rejected", "guest", "executor", "returned", "delivered", "ended"}),
    "response_end": frozenset({"idle", "tool_wait"}),
}

# Clocks an event may name in ``src.clock`` besides adapter-specific ones.
CLOCK_HOST = "host_monotonic"      # absolute reading of the runner's own monotonic clock
CLOCK_ENGINE = "engine_monotonic"  # monotonic clock of a separate audio or model process
CLOCK_GUEST = "guest_monotonic"    # monotonic clock inside the controlled machine

Event = dict[str, Any]


def is_extension(kind: str) -> bool:
    """True for a diagnostic ``x.<adapter>.<name>`` kind."""
    parts = kind.split(".")
    return len(parts) >= 3 and parts[0] == "x" and all(parts)


@dataclass(frozen=True)
class TraceHeader:
    """First line of a trace: what was recorded, on which clock, by which adapter."""

    suite: str
    item_id: str
    clock: str = "runner_monotonic"
    t0_utc: str | None = None
    adapter: str | None = None
    capabilities: tuple[str, ...] = ()
    version: int = TRACE_VERSION

    def to_json(self) -> dict[str, Any]:
        return {"kind": HEADER_KIND, "version": self.version, "suite": self.suite, "item_id": self.item_id,
                "clock": self.clock, "t0_utc": self.t0_utc, "adapter": self.adapter,
                "capabilities": sorted(self.capabilities)}

    @classmethod
    def from_json(cls, obj: Mapping[str, Any]) -> "TraceHeader":
        if obj.get("kind") != HEADER_KIND:
            raise ValueError("trace does not start with a trace_header line")
        if obj.get("version") != TRACE_VERSION:
            raise ValueError(f"unsupported trace version {obj.get('version')!r}")
        return cls(suite=obj["suite"], item_id=obj["item_id"], clock=obj.get("clock", "runner_monotonic"),
                   t0_utc=obj.get("t0_utc"), adapter=obj.get("adapter"),
                   capabilities=tuple(obj.get("capabilities") or ()))
