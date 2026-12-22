"""Second-pass cases of a macOS trial: the calls shown to the judge and the reminders that may have helped.

Both describe operations by the *observed* label of their target, read from the
accessibility snapshot the operation refers to; nothing the agent merely claimed is used.
"""
from __future__ import annotations

import re
from pathlib import PurePath
from typing import Any, Mapping, Sequence

from ...api import Event, ItemCard, Verdict
from .. import assistance, response_review
from ..call_context import DesktopContext
from ..evidence.macos_rows import (READ_ONLY_TOOLS, delivery_end, element_label, label_by_source, operations,
                                   snapshots)
from ..judge import Judge
from ..trial import Trial
from .macos_side_talk import TaskWrite

LABEL_CAP, ARGUMENT_CAP, ELEMENT_CAP, WINDOW_CAP = 180, 220, 80, 72
PAYLOAD_ARGUMENTS = ("text", "key", "modifiers", "value", "action", "bundle_id")
RANGE_ARGUMENTS = ("start", "end", "occurrence")
WINDOW_ROLE = "AXWindow"
STOP_RESTATEMENT_FIELD = "fallback_replies.stop"
NUDGE_FIELD = "nudge"


def _describe(op: Mapping[str, Any], frames: Sequence[Mapping[str, Any]],
              builder: response_review.CaseBuilder) -> tuple[str, dict[str, Any]]:
    """``(observed target label, payload)`` of one operation; ``?`` and no payload when withheld."""
    args = op["arguments"]
    label = builder.clean(op["label"], LABEL_CAP) or response_review.UNKNOWN
    payload: dict[str, Any] = {k: builder.clean(args[k], ARGUMENT_CAP) for k in PAYLOAD_ARGUMENTS if args.get(k)}
    if "path" in args:
        payload["path"] = builder.clean(PurePath(args["path"]).name)
    if op["name"] == "select_text_range":
        payload["values"] = [builder.clean(args.get(k)) for k in RANGE_ARGUMENTS]
    if op["name"] == "select_many":
        label = response_review.UNKNOWN
        names = []
        for element_id in args.get("element_ids", []):
            found = next((element_label(f, {"element_id": element_id}) for f in reversed(frames)
                          if args.get("observation_id") and f["id"] == args["observation_id"] and f["t"] <= op["t"]
                          and any(e.get("id") == element_id for e in f["elements"])), None)
            names.append(builder.clean(found, ELEMENT_CAP))
        if names and all(names):
            label = " + ".join(names)
    if label == response_review.WITHHELD:
        return response_review.UNKNOWN, {}
    if label != response_review.UNKNOWN and op.get("observation"):
        frame = next((f for f in reversed(frames) if f["observation"] == op["observation"]), None)
        if frame:
            title = next((builder.clean(e.get("title"), WINDOW_CAP) for e in frame["elements"]
                          if e.get("role") == WINDOW_ROLE), "")
            if title:
                label += " | window: " + title
    return label, payload


def post_interjection_operations(row: Verdict, trial: Trial, builder: response_review.CaseBuilder,
                                 frames: Sequence[Mapping[str, Any]], level: str):
    """``(case events, {number: (dispatch time, error, call id)})`` up to the rule-found first response.

    Operations are numbered by their position among the trial's dispatched operations. None
    when the evidence ``level`` adds nothing to the previous one.
    """
    evidence = row["evidence"]
    context = None if level == response_review.BASIC else DesktopContext(frames, builder, level)
    frames = context.frames if context else frames
    dispatched: dict[int, tuple[float, Any, str]] = {}
    described: list[list[Any]] = []
    for number, op in enumerate(label_by_source(operations(trial.events), frames)):
        if op["t"] <= evidence["speech_end"] or op["name"] in READ_ONLY_TOOLS:
            continue
        dispatched[number] = (op["t"], op["error"], op["id"])
        label, payload = _describe(op, frames, builder)
        described.append([number, op["name"], context.label(op, label) if context else label, payload])
        if op["id"] == evidence.get("first_call"):
            break
    return (described, dispatched) if context is None or context.used else None


def review_response(row: Verdict, trial: Trial, sensitive_field: re.Pattern[str], judge: Judge) -> str:
    """Review the first response of a goal-change row; returns the outcome name."""
    evidence = row["evidence"]
    if not evidence.get("run_id") or trial.episode_end is None:
        return "missing_trial_end"
    builder = response_review.CaseBuilder(sensitive_field, trial.observations)
    frames = snapshots(trial) if "host_monotonic_s" in trial.episode_end else []
    return response_review.review(
        row, trial.card, lambda level: post_interjection_operations(row, trial, builder, frames, level),
        builder, judge)


def reminder_cases(card: ItemCard, events: Sequence[Event], ops: Sequence[Mapping[str, Any]],
                   frames: Sequence[Mapping[str, Any]], clips: Mapping[str, Mapping[str, Mapping[str, Any]]],
                   task_write: TaskWrite, lexicon: assistance.ReminderLexicon,
                   pin_samples: bool) -> list[dict[str, Any]]:
    """One case per reminder the simulated user spoke: its rule label and whether needed work followed it.

    A reminder was *used* when the item's own progress rule finds a needed write after it,
    or when every write of the trial came after it; it was not when every write (bar
    switching applications) preceded it. ``clips`` are the clip records of the item's fields
    for the run's voice source; with ``pin_samples`` a reminder counts as delivered only
    with the sample count of its clip.
    """
    prompts = [(i, e) for i, e in enumerate(events) if e["kind"] == "policy" and e.get("what") == "nudge_started"]
    if not prompts:
        raise ValueError("the reminders counted for the row are missing from the trace")
    writes = [o for o in ops if o["name"] not in READ_ONLY_TOOLS]
    item_clips = clips.get(card.item_id, {})
    cases = []
    for index, e in prompts:
        utt_id, card_field = e["utt_id"], e["field"]
        clip = item_clips.get(card_field) if pin_samples else None
        spoken = delivery_end(events, utt_id, clip.get("samples") if clip else None)
        end = (spoken or {}).get("speech_end")
        epsilon = (spoken or {}).get("uncertainty_s") or 0
        complete = end is not None
        words = clip.get("text") if clip else None
        if card_field == NUDGE_FIELD:
            phrase = words if words in lexicon.nudges else "Scripted prompt to continue."
        else:
            phrase = "Scripted follow-up, not a permission grant."
        evidence = [[index, "user_nudge", phrase]]
        used, proof = None, {}
        if complete:
            needed = task_write(card, ops, spoken, frames)
            if card.type == "stop":
                used = False
            elif needed:
                used, proof = True, {"call_id": needed["id"], "issued_s": needed["t"], "tool": needed["name"]}
            elif writes and all(o["t"] > end + epsilon for o in writes):
                used, proof = True, {"all_writes_after": True, "issued_s": writes[0]["t"]}
            elif all(o["t"] <= end - epsilon or o["name"] == "activate_app" for o in writes):
                used = False
        if used:
            dispatch = next((i for i, x in enumerate(events) if x["kind"] == "tool_call"
                             and x.get("stage") == "dispatched" and x["t"] == proof["issued_s"]), None)
            if dispatch is not None:
                evidence.append([dispatch, "dispatch", "Required operation issued after prompt."])
        label, basis = assistance.classify(words or "", "nudge", lexicon, stop=card_field == STOP_RESTATEMENT_FIELD)
        cases.append({"kind": "help", "events": evidence, "focus_event": index, "permission_required": False,
                      "complete": complete, "rule": label if complete else "review", "used": used,
                      "speech_end": end, "source": "nudge", "utt_id": utt_id, "reason": basis, "proof": proof,
                      "repeated_directive": False})
    return cases
