"""Structural validation of a trace against the v1 vocabulary."""
from __future__ import annotations

import json
from math import isfinite
from pathlib import Path

from duplexcua.api import CAPABILITIES, CORE_KINDS, STAGES, TraceHeader, is_extension

MAX_PROBLEMS = 50


def validate_trace(path: str | Path) -> list[str]:
    """Return the problems found in a trace file; an empty list means it is well formed.

    Checked: the header line, that every event has a finite ``t`` and a known
    ``kind`` (core or ``x.<adapter>.<name>``), the required fields of each core
    kind, the ``stage`` of a core event, the shape of ``src``, and that exactly
    one ``episode_end`` exists.
    """
    problems: list[str] = []
    lines = Path(path).read_bytes().splitlines()
    if not lines:
        return ["empty file"]
    try:
        header = TraceHeader.from_json(json.loads(lines[0]))
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return [f"line 1: invalid header ({exc})"]
    unknown = set(header.capabilities) - CAPABILITIES
    if unknown:
        problems.append(f"line 1: unknown capabilities {sorted(unknown)}")
    ends = 0
    for number, raw in enumerate(lines[1:], start=2):
        if len(problems) >= MAX_PROBLEMS:
            problems.append("more problems not shown")
            break
        try:
            event = json.loads(raw)
        except ValueError:
            problems.append(f"line {number}: not JSON")
            continue
        if not isinstance(event, dict):
            problems.append(f"line {number}: not an object")
            continue
        kind, t = event.get("kind"), event.get("t")
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not isfinite(t):
            problems.append(f"line {number}: missing or invalid t")
        if not isinstance(kind, str):
            problems.append(f"line {number}: missing kind")
        elif kind in CORE_KINDS:
            missing = [name for name in CORE_KINDS[kind] if name not in event]
            if missing:
                problems.append(f"line {number}: {kind} lacks {missing}")
            if kind in STAGES and "stage" in event and not _known_stage(kind, event["stage"]):
                problems.append(f"line {number}: {kind} has unknown stage {event['stage']!r}")
            ends += kind == "episode_end"
        elif not is_extension(kind):
            problems.append(f"line {number}: unknown kind {kind!r}")
        if "src" in event and not _valid_source(event["src"]):
            problems.append(f"line {number}: invalid src")
    if ends != 1 and len(problems) < MAX_PROBLEMS:
        problems.append(f"expected one episode_end, found {ends}")
    return problems


def _known_stage(kind: str, stage: object) -> bool:
    return isinstance(stage, str) and stage in STAGES[kind]


def _is_number(value: object) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and isfinite(value)


def _valid_source(src: object) -> bool:
    """``src`` names a clock and the finite reading on it; ``uncertainty_s`` is a number or null."""
    if not isinstance(src, dict) or not isinstance(src.get("clock"), str) or not _is_number(src.get("raw_t")):
        return False
    uncertainty = src.get("uncertainty_s")
    return uncertainty is None or _is_number(uncertainty)
