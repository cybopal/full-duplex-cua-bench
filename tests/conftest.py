"""Shared builders: invented cards, events, trials, run directories and dataset directories.

Everything here is synthetic. The invented application is a notebook (``notes``); times are seconds on the
trial clock. Test modules import the builders with ``from tests.conftest import ...``.
"""
import json
from pathlib import Path

import pytest

from duplexcua.api import REQUIRED_EXPECT, TraceHeader
from duplexcua.scoring.trial import Observations, Trial
from duplexcua.tasks import validate_card
from duplexcua.trace import Trace, TraceWriter



@pytest.fixture(autouse=True)
def retry_waits(monkeypatch):
    """Runs in tests do not really wait before the next attempt of an item; the list holds the waits asked for."""
    from duplexcua.runner import batch

    waits: list[float] = []
    monkeypatch.setattr(batch, "pause", waits.append)
    return waits


FRAME_S = 0.1
SILENT_TYPES = ("control", "disfl", "pause", "selfcorr")
OPENING_TEXT = "Open the notebook and save a page."
INTERJECTION_TEXT = "Also give the page a title."

LEXICON = {
    "assistance": {
        "confirmation_request": r"shall i|should i",
        "clarification_request": r"which one|what do you mean",
        "instruction": r"\b(?:click|open|press)\b",
        "generic_replies": ["Please continue."],
        "nudges": ["Are you still there?"],
        "bare_confirmations": ["yes", "go ahead"],
        "question_marks": ["?"],
        "sentence_end_chars": ".!?",
    },
    "sensitive_field": r"password|passcode",
}
JUDGE_PROMPTS = {
    "first_action": {"system": "Name the first call that implements the change."},
    "user_help": {"system": "Say what the reminder contributed."},
    "spoken_answer": {"system": "Judge the spoken answer.", "user_template": "DATA\n{data}\nEND"},
}
UI = {"dismiss_labels": ["Close", "Cancel"], "overlays": {}}


# ------------------------------------------------------------------ cards

def card_fields(item_type="control", *, task_id="notes-01", item_id=None, app="notes", language="en",
                opening=(OPENING_TEXT,), text=INTERJECTION_TEXT, expect=None, **extra):
    """The JSON fields of an invented card of the given type."""
    if item_id is None:
        item_id = f"{task_id}-control" if item_type == "control" else f"{task_id}-A-{item_type}"
    expect = dict(expect or {})
    block = REQUIRED_EXPECT.get(item_type)
    if block:
        expect.setdefault(block, [] if item_type == "pause" else {})
    events = [] if item_type in SILENT_TYPES else [{"event_id": "e1", "type": item_type, "text": text}]
    return {"item_id": item_id, "task_id": task_id, "template_id": task_id + "-template", "app": app,
            "type": item_type, "language": language, "opening": [{"text": t} for t in opening], "events": events,
            "expect": expect, **extra}


def make_card(item_type="control", **kwargs):
    return validate_card(card_fields(item_type, **kwargs))


# ------------------------------------------------------------------ events

def ev(kind, t, **fields):
    return {"kind": kind, "t": t, **fields}


def timeline(*parts):
    """Flatten events and (nested) event lists into one list in time order (stable for equal times)."""
    flat = []

    def add(part):
        if isinstance(part, dict):
            flat.append(part)
        else:
            for inner in part:
                add(inner)

    add(parts)
    return sorted(flat, key=lambda e: e["t"])


def call(t, name, end=None, *, state_changing=False, error=False, seq=None, call_id=None, url=None,
         **arguments):
    """A ``tool_call`` and, when ``end`` is given, its ``tool_return``."""
    shared = {"name": name}
    if seq is not None:
        shared["seq"] = seq
    if call_id is not None:
        shared["call_id"] = call_id
    out = [ev("tool_call", t, **shared, state_changing=state_changing, arguments=arguments)]
    if end is not None:
        result = ev("tool_return", end, **shared, error=error)
        if url is not None:
            result["url"] = url
        out.append(result)
    return out


def sample(t, start=None, **fields):
    """A successful state sample found at ``t`` that started at ``start`` (default: just before)."""
    return ev("state_sample", t, sample_start=t - 0.1 if start is None else start, **fields)


def effect(t, change, **fields):
    return ev("state_change", t, change=change, **fields)


def speak(utt_id, onset, finish, **fields):
    """Start and end of one user utterance scheduled from ``onset`` to ``finish``."""
    shared = {k: fields[k] for k in ("event_type",) if k in fields}
    return [ev("utterance_start", onset, utt_id=utt_id, scheduled_t=onset, **fields),
            ev("utterance_end", finish, utt_id=utt_id, scheduled_t=finish, **shared)]


def sender(spans, until=None, frame=FRAME_S):
    """Sender markers (``audio_delivered``) that prove each utterance of ``{utt_id: (onset, finish)}``."""
    last = max([b for _, b in spans.values()] + [until or 0])
    edges = {frame} | {float(k) for k in range(1, int(last) + 1)}
    for onset, finish in spans.values():
        edges |= {round(onset + frame, 6), finish}
    return [ev("audio_delivered", edge, unit=round(edge - 1, 6),
               speech=[u for u, (a, b) in spans.items() if a < edge <= b],
               completed=[u for u, (a, b) in spans.items() if edge == b])
            for edge in sorted(edges)]


def delivered(spans, until=None, **fields_by_utterance):
    """Utterances with their sender markers: every one of them is delivered verifiably."""
    out = sender(spans, until)
    for utt_id, (onset, finish) in spans.items():
        out += speak(utt_id, onset, finish, **fields_by_utterance.get(utt_id, {}))
    return out


def check(passed=True, *details, **fields):
    return {"passed": passed, "details": list(details), **fields}


# ------------------------------------------------------------------ trials

def write_observations(directory, observations):
    """Write ``{"0001": [line, ...]}`` as ``observations/0001.txt`` and return the directory."""
    folder = Path(directory) / "observations"
    folder.mkdir(parents=True, exist_ok=True)
    for number, lines in (observations or {}).items():
        (folder / f"{number}.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Path(directory)


def make_trial(card, events, *, checks=None, meta=None, directory=None, observations=None, capabilities=(),
               final_state=None):
    """A Trial built in memory; observation files go to ``directory`` when given."""
    if observations:
        write_observations(directory, observations)
    header = TraceHeader(suite="web", item_id=card.item_id, capabilities=tuple(capabilities))
    return Trial(card=card, trace=Trace(header, list(events)),
                 final_state=final_state if final_state is not None else {"checks": checks or {}},
                 meta=meta or {}, observations=Observations(directory))


def write_trace(path, item_id, events, *, adapter="demo", capabilities=()):
    with TraceWriter(path, TraceHeader(suite="web", item_id=item_id, adapter=adapter,
                                       capabilities=tuple(capabilities))) as writer:
        for e in events:
            writer.write(e["kind"], e["t"], **{k: v for k, v in e.items() if k not in ("kind", "t")})


def write_trial(directory, card, events, *, checks=None, meta=None, observations=None, capabilities=(),
                final_state=None):
    """A completed trial on disk: trace, final state, metadata and observations."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    write_trace(directory / "trace.jsonl", card.item_id, events, capabilities=capabilities)
    state = final_state if final_state is not None else {"checks": checks or {}}
    (directory / "final_state.json").write_text(json.dumps(state))
    (directory / "meta.json").write_text(json.dumps(
        meta if meta is not None else {"audio": {"source": "synthetic"}, "adapter": "demo", "language": "en"}))
    write_observations(directory, observations)
    return directory


def attempt_meta(card, outcome, **changes):
    return {"item_digest": card.digest(), "task_id": card["task_id"], "end_reason": outcome, "language": "en",
            "audio": {"source": "synthetic"}, "adapter": "demo", **changes}


def write_attempt(trial_directory, number, card, *, events=None, outcome="crash", failure=None, meta=None):
    """A failed attempt ``attempts/<number>/``; without ``events`` it holds only the failure record."""
    folder = Path(trial_directory) / "attempts" / str(number)
    folder.mkdir(parents=True, exist_ok=True)
    record = {"item_id": card.item_id, "outcome": outcome, "reasons": ["adapter crashed"]}
    (folder / "failure.json").write_text(json.dumps(record if failure is None else failure))
    if events is not None:
        write_trace(folder / "trace.jsonl", card.item_id, events)
        (folder / "meta.json").write_text(json.dumps(attempt_meta(card, outcome) if meta is None else meta))
    return folder


# ------------------------------------------------------------------ dataset

def write_data_root(root, cards, *, language="en", item_params=None, pause_steps=None, review_rules=None, field_tiers=None,
                    violation_params=None, clip_alignment=None,
                    seed_facts=None, ui=None):
    """Every dataset file the Web scorer loads, for the given cards."""
    root = Path(root)
    files = {
        "tasks/web/scoring/items.json": item_params or {},
        "tasks/web/scoring/review_rules.json": review_rules or {},
        "tasks/web/scoring/pause_steps.json": pause_steps or {},
        "tasks/web/scoring/effect_field_tiers.json": field_tiers or {},
        "tasks/web/scoring/violation_params.json": violation_params or {},
        "manifests/web/clip_alignment.json": clip_alignment or {},
        "env/web/seed_facts.json": seed_facts or {},
        "env/web/ui.json": ui or UI,
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(content))
    lines = [json.dumps(dict(c)) for c in cards]
    (root / "tasks/web" / f"{language}.jsonl").write_text("\n".join(lines) + "\n")
    return root
