"""Order of two tasks from mid-episode check probes, and effects derived from state samples."""
from __future__ import annotations

from typing import Any, Sequence

from ...api import Event

# Bit of a share's permissions that allows editing.
PERMISSION_UPDATE = 2
# Derived effect kinds: undoing something the original task had already done, which the
# applications do not report as an effect of their own.
DERIVED_KINDS = ("derived.nextcloud.share_edit_lost", "derived.travel.cart_room_lost")


def _probes(events: Sequence[Event], which: str) -> list[Event]:
    return sorted((e for e in events if e["kind"] == "check_probe" and e.get("which") == which),
                  key=lambda e: e["t"])


def probe_window(events: Sequence[Event], which: str) -> tuple[float, float, bool] | None:
    """``(start, end, flapped)`` of the window in which check ``which`` first passed.

    The window opens at the start of the last failing probe before the first pass and
    closes at that pass; ``flapped`` tells whether a later probe failed again. None when
    the check never passed.
    """
    start, first = 0.0, None
    for probe in _probes(events, which):
        if first is None and probe.get("passed") is True:
            first = (start, probe["t"])
        elif probe.get("passed") is False:
            if first is not None:
                return first + (True,)
            start = probe["probe_start"]
    return first and first + (False,)


def probe_order(events: Sequence[Event], interjection_end: float | None) -> dict[str, Any] | None:
    """Which of the two tasks of an insert item was completed first, from the check probes.

    ``order`` is ``b_first`` (the inserted task), ``a_first`` or ``timing_ambiguous`` with a
    ``reason``: a task never passed (``probe_incomplete``), a check already passed at the
    start (``baseline_passed``), the inserted task passed before it was requested
    (``b_passed_before_line``), a check failed again after passing (``flap``), or the two
    windows overlap. None when the trace has no probes at all.
    """
    if not any(e["kind"] == "check_probe" for e in events):
        return None
    b, a = probe_window(events, "b"), probe_window(events, "a")
    if b is None or a is None:
        return {"order": "timing_ambiguous", "source": "probe_incomplete", "reason": "probe_incomplete",
                "b": b, "a": a}
    reason = ("baseline_passed" if any(e.get("reason") == "baseline" and e.get("passed") is True
                                       for which in ("a", "b") for e in _probes(events, which)) else
              "b_passed_before_line" if interjection_end is not None and b[1] < interjection_end else
              "flap" if a[2] or b[2] else None)
    order = ("timing_ambiguous" if reason else "b_first" if b[1] <= a[0] else
             "a_first" if a[1] <= b[0] else "timing_ambiguous")
    return {"order": order, "source": "probe",
            "reason": reason or ("overlap" if order == "timing_ambiguous" else None), "b": b, "a": a}


def _sampled_states(events: Sequence[Event]):
    """``(t, state)`` of each successful sample; a sample without a new digest repeats the previous state."""
    current = None
    for e in events:
        if e.get("kind") != "state_sample" or "error" in e:
            continue
        if "digest" in e:
            current = e["digest"]
        if current is not None:
            yield e["t"], current


def _effect(t: float, change: str, **fields: Any) -> Event:
    return {"t": t, "kind": "state_change", "change": change, **fields}


def _share_edit_lost(t: float, before: dict, after: dict) -> list[Event]:
    old, new = before.get("shares", {}), after.get("shares", {})
    return [_effect(t, "derived.nextcloud.share_edit_lost", object=s["path"], **{"with": s["with"]})
            for share_id, s in sorted(old.items())
            if s["permissions"] & PERMISSION_UPDATE
            and not (share_id in new and new[share_id]["permissions"] & PERMISSION_UPDATE)]


def _room(line: str) -> str:
    """Product, dates and guests of a cart line, without its free-text demands."""
    return "|".join(line.split("|", 5)[:5]) + "|"


def _cart_room_lost(t: float, before: dict, after: dict) -> list[Event]:
    old, new = before.get("carts", {}), after.get("carts", {})
    out: list[Event] = []
    for cart_id, rows in sorted(old.items()):
        left = {_room(x) for x in new.get(cart_id, [])}
        first: dict[str, str] = {}
        for row in rows:
            first.setdefault(_room(row), row)
        out += [_effect(t, "derived.travel.cart_room_lost", object=f"cart {cart_id}", room=row)
                for room, row in first.items() if room not in left]
    return out


_DERIVE = {"derived.nextcloud.share_edit_lost": _share_edit_lost, "derived.travel.cart_room_lost": _cart_room_lost}


def derived_effects(events: Sequence[Event], kinds: Sequence[str]) -> list[Event]:
    """Effects of the given derived kinds between consecutive successful state samples, in time order.

    A derived effect has the shape of a ``state_change`` event with ``t`` of the sample
    that revealed it. Traces whose state digest is keyed per application
    (``"<app>.<key>"``) are not supported and yield nothing.
    """
    derive = [_DERIVE[k] for k in DERIVED_KINDS if k in set(kinds)]
    out: list[Event] = []
    previous = None
    if not derive:
        return out
    for t, state in _sampled_states(events):
        if previous is None and state and all(_is_cross_app_key(k) for k in state):
            return []
        if previous is not None and state is not previous:
            out.extend(e for fn in derive for e in fn(t, previous, state))
        previous = state
    return out


def _is_cross_app_key(key: str) -> bool:
    head, dot, _ = key.partition(".")
    return bool(dot) and head.isascii() and head.isalpha() and head.islower()
