"""Evidence read from a macOS trace by the process rules: executed operations and delivered speech.

A macOS runner sees one tool call at several points (``stage`` of ``tool_call`` /
``tool_return``) and one utterance at several points (``stage`` of ``utterance_start``).
The readers here join those events by ``call_id`` and ``utt_id``:

* :func:`executed_operations`: the calls that were executed, with their times on the trace clock;
* :func:`delivery_timing`: for each utterance of the card, when it was sent and received;
* :func:`responses_after_receipt`: whether a model response started after the model had
  received an utterance in full.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from ...api import Event, ItemCard
from ...matching.operations import Operation as Operation
from .macos_rows import RUNNER_CALL_PREFIX, policy, staged

DELIVERY_FULL = "full"
DELIVERY_PARTIAL = "partially_delivered"
DELIVERY_DETECTED = "detected_not_confirmed"
DELIVERY_NONE = "not_delivered"
OPENING_TRIGGER = "opening"


def is_runner_call(call_id: Any) -> bool:
    return str(call_id if call_id is not None else "").startswith(RUNNER_CALL_PREFIX)


def model_call_id(event: Event) -> Any:
    """The id the model gave the call: an executor event names it in ``model_call_id`` when its own id differs."""
    return event.get("model_call_id") or event.get("call_id")


def _arguments(event: Mapping[str, Any]) -> Mapping[str, Any]:
    arguments = event.get("arguments")
    return arguments if isinstance(arguments, Mapping) else {}


def response_of_calls(events: Sequence[Event]) -> dict[Any, Any]:
    """``{call_id: response_id}`` of the model response that issued each call."""
    return {e.get("call_id"): e["response_id"] for e in events
            if e["kind"] == "tool_call" and e.get("stage") in ("requested", "issued") and e.get("response_id")}


def executed_operations(events: Sequence[Event]) -> list[Operation]:
    """The agent's executed tool calls in start order.

    A call is taken from the executor's record of it; a call the runner dispatched without an
    executor record is taken from the dispatch and the returned result.
    """
    responses = response_of_calls(events)
    executed = [e for e in events if e.get("stage") == "executor" and e["kind"] in ("tool_call", "tool_return")
                and not is_runner_call(model_call_id(e))]
    ends = {model_call_id(e): e for e in executed if e["kind"] == "tool_return"}
    found: dict[Any, Operation] = {}
    for start in executed:
        call_id = model_call_id(start)
        if start["kind"] != "tool_call" or call_id in found:
            continue
        end = ends.get(call_id, {})
        found[call_id] = Operation(tool=start.get("name"), arguments=_arguments(start), call_id=call_id,
                                   response_id=responses.get(call_id), t=start["t"], end_t=end.get("t"),
                                   observation=end.get("observation"), error=end.get("error", False))
    unrecorded = [call for call in _dispatched(events, responses) if call.call_id not in found]
    return sorted([*found.values(), *unrecorded], key=lambda operation: operation.t)


def _dispatched(events: Sequence[Event], responses: Mapping[Any, Any]) -> list[Operation]:
    requests = {e.get("call_id"): e for e in staged(events, "tool_call", "requested")}
    returns = {e.get("call_id"): e for e in staged(events, "tool_return", "returned")}
    calls = []
    for dispatch in staged(events, "tool_call", "dispatched"):
        call_id = dispatch.get("call_id")
        if is_runner_call(call_id):
            continue
        request, result = requests.get(call_id, {}), returns.get(call_id, {})
        calls.append(Operation(tool=request.get("name"), arguments=_arguments(request), call_id=call_id,
                               response_id=responses.get(call_id), t=dispatch["t"], end_t=result.get("t")))
    return calls


def requested_call_count(events: Sequence[Event]) -> int:
    """Number of distinct calls the agent issued, whether or not they passed validation."""
    return len({e["call_id"] for e in staged(events, "tool_call", "requested")
                if e.get("call_id") and not is_runner_call(e["call_id"])})


def utterance_ids(card: ItemCard) -> list[str]:
    """Ids of the clips the card has the user speak: the opening segments, then the interjection."""
    return opening_ids(card) + [event["event_id"] for event in card["events"]]


def opening_ids(card: ItemCard) -> list[str]:
    return [f"opening-{index + 1}" for index in range(len(card["opening"]))]


def _about(events: Sequence[Event], utt_id: str) -> list[Event]:
    return [e for e in events if e.get("event_id", e.get("utt_id")) == utt_id]


def delivery_status(events: Sequence[Event], utt_id: str) -> str:
    """How far one utterance got: received in full, cut off, only detected, or not delivered."""
    about = _about(events, utt_id)
    if any(utt_id in (e.get("received") or {}).get("complete", ()) for e in events):
        return DELIVERY_FULL
    if any(e["kind"] == "vad_speech_stopped" for e in about):
        return DELIVERY_PARTIAL
    if any(e["kind"] == "vad_speech_started" for e in about):
        return DELIVERY_DETECTED
    return DELIVERY_NONE


def delivery_timing(card: ItemCard, events: Sequence[Event]) -> list[dict[str, Any]]:
    """One row per utterance of the card, in speaking order.

    ``sent_t``: the first chunk with voice was sent. ``received_t``: the model had received a
    first piece of it. ``delivery``: see :func:`delivery_status`. ``trigger_method``: the rule
    that released it (``opening`` for an opening segment).
    """
    openings = set(opening_ids(card))
    rows = []
    for utt_id in utterance_ids(card):
        about = _about(events, utt_id)
        sent = next((e.get("t") for e in about if e["kind"] == "utterance_start" and e.get("stage") == "first_chunk"),
                    None)
        received = next((e.get("t") for e in events if utt_id in (e.get("received") or {}).get("first", ())), None)
        method = next((e["trigger_method"] for e in about if e.get("trigger_method")),
                      OPENING_TRIGGER if utt_id in openings else None)
        rows.append({"utt_id": utt_id, "sent_t": sent, "received_t": received,
                     "delivery": delivery_status(events, utt_id), "trigger_method": method})
    return rows


def complete_receipt_index(events: Sequence[Event], utt_id: str) -> int | None:
    """Index of the event at which the model had received all of an utterance, or None."""
    return next((index for index, e in enumerate(events)
                 if utt_id in (e.get("received") or {}).get("complete", ())), None)


def responses_after_receipt(events: Sequence[Event], utt_id: str) -> Callable[[Any], bool | None]:
    """A function telling whether a response (by id) started after the model had received the utterance in full.

    Decided by the order of the two events in the trace, not by their times: a late execution of
    a call from an earlier response still belongs to the time before. The function returns None
    when the response is not identified, never started, or the utterance was never received in full.
    """
    received = complete_receipt_index(events, utt_id)
    started: dict[Any, int] = {}
    for index, e in enumerate(events):
        if e["kind"] == "response_start":
            started.setdefault(e.get("response_id"), index)

    def follows(response_id: Any) -> bool | None:
        if not response_id or received is None or response_id not in started:
            return None
        return started[response_id] > received

    return follows


def reminded(events: Sequence[Event]) -> bool:
    """Whether the simulated user spoke a reminder to continue."""
    queued = {(e.get("receipt") or {}).get("utt_id") for e in policy(events, "nudge_requested")
              if (e.get("receipt") or {}).get("queued")}
    return bool(policy(events, "nudge_started")) or any(
        e.get("utt_id") in queued for e in staged(events, "utterance_start", "first_chunk"))
