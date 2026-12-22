"""Builders for invented macOS trials: staged tool calls, received speech, played speech, observations.

The invented application is a notebook; all ids, texts and times are made up.
"""
import json
from pathlib import Path

from tests.conftest import ev
from tests.tasks.test_macos_cards import macos_fields
from duplexcua.api import TraceHeader
from duplexcua.scoring.trial import Observations, Trial
from duplexcua.tasks import validate_card
from duplexcua.trace import Trace

OPENING, REMARK = "opening-1", "e1"


def macos_card(item_type="control", *, process=None, **changes):
    """An invented macOS card; ``process`` replaces its process rules."""
    fields = macos_fields(item_type, **changes)
    if process is not None:
        fields["macos"]["process"] = process
    return validate_card(fields, "macos")


def operation(call_id, tool, t, end=None, *, response_id="r1", arguments=None, observation=None, error=False,
              executed=True, issued_as="action"):
    """Every event of one tool call: request, issue, dispatch, execution on the machine, result."""
    arguments = arguments or {}
    events = [ev("tool_call", t - 0.03, stage="requested", call_id=call_id, name=tool, arguments=arguments,
                 response_id=response_id),
              ev("tool_call", t - 0.02, stage="issued", issued_as=issued_as, call_id=call_id, name=tool,
                 response_id=response_id),
              ev("tool_call", t - 0.01, stage="dispatched", call_id=call_id, name=tool)]
    if executed:
        events.append(ev("tool_call", t, stage="executor", call_id="x-" + call_id, model_call_id=call_id, name=tool,
                         arguments=arguments))
    if end is not None:
        if executed:
            result = ev("tool_return", end, stage="executor", call_id="x-" + call_id, model_call_id=call_id,
                        name=tool, error=error)
            if observation:
                result["observation"] = observation
            events.append(result)
        events += [ev("tool_return", end + 0.01, stage="returned", call_id=call_id, name=tool, error=error),
                   ev("tool_return", end + 0.02, stage="delivered", call_id=call_id, name=tool),
                   ev("tool_return", end + 0.03, stage="ended", call_id=call_id, name=tool)]
    return events


def response(response_id, t):
    return ev("response_start", t, response_id=response_id)


def spoken(utt_id, sent, received=None, *, full=True, method=None):
    """A user utterance: first voiced chunk at ``sent``, received by the model at ``received`` (None: never)."""
    events = [ev("utterance_start", sent, stage="first_chunk", utt_id=utt_id),
              ev("utterance_start", sent, stage="voice", utt_id=utt_id)]
    if method:
        events.insert(0, ev("trigger_fired", sent - 0.1, event_id=utt_id, trigger_method=method))
    if received is not None:
        events.append(ev("input_received", received, utt_id=utt_id, event_id=utt_id,
                         delivery="full" if full else "partial",
                         received={"first": [utt_id], "complete": [utt_id] if full else []}))
    return events


def said(text, t, *, response_id="r1"):
    """A played speech segment of the agent, as the speech projection writes it."""
    return ev("agent_speech", t, source="say", channel="voice", response_id=response_id, item_id=f"a-{t}",
              text=text, timing_unknown=False, played_partial=False)


def played(text, t, *, response_id="r1", duration_ms=800):
    """Playback of one audio item from start to end, uninterrupted."""
    item_id = f"a-{t}"
    return [ev("agent_audio_start", t, item_id=item_id, response_id=response_id),
            ev("agent_audio_end", t + duration_ms / 1000, item_id=item_id, response_id=response_id,
               interrupted=False, played_ms=duration_ms, received_ms=duration_ms, transcript=text)]


def ordered(*parts):
    """Flatten into one event list in time order (stable)."""
    flat = []
    for part in parts:
        flat.extend([part] if isinstance(part, dict) else part)
    return sorted(flat, key=lambda e: e["t"])


def element(element_id, role, *, parent=None, title=None, box=None, **fields):
    row = {"id": element_id, "role": role, "parent_id": parent, **fields}
    if title is not None:
        row["title"] = title
    if box is not None:
        row["bounds"] = dict(zip(("x", "y", "width", "height"), box))
    return row


def write_observation(directory, number, elements, *, observation_id="obs-1", ok=True, **fields):
    """Store ``observations/<number>.json`` and return its reference."""
    folder = Path(directory) / "observations"
    folder.mkdir(parents=True, exist_ok=True)
    document = {"tool": "observe", "guest_result": {"ok": ok, "observation_id": observation_id,
                                                    "elements": elements, **fields}}
    (folder / f"{number}.json").write_text(json.dumps(document))
    return f"observations/{number}.json"


def macos_trial(card, events, *, state=None, meta=None, directory=None, recorded=None):
    """A Trial in memory; ``state`` is the collected state (None with ``recorded``: a trial stored without it)."""
    final_state = {"version": 1, "state": state, "checks": {"recorded": recorded} if recorded else {}}
    header = TraceHeader(suite="macos", item_id=card.item_id, capabilities=("input_receipts", "playback"))
    return Trial(card=card, trace=Trace(header, list(events)), final_state=final_state, meta=meta or {},
                 observations=Observations(directory))
