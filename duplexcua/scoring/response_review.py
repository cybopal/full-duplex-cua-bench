"""Responsiveness review: when the rules could not date the first response, ask the judge which call it was.

The judge sees an anonymous case: the opening request, the interjection, and the calls
issued after the interjection, each described by the *observed* label of its target
(from the stored observation the agent acted on) and its payload. The judge only names
a call; the response time is always computed here from the trace. The review never
changes the task or adjustment verdict.

A suite supplies the described calls as ``(case events, dispatched)``: case events are
``[number, tool, target label, payload]`` and ``dispatched`` maps a number to
``(dispatch time, error, call reference)``. ``post_interjection_calls`` builds them from the
page snapshots of a browser trace.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Mapping, Sequence

from ..api import Event, ItemCard, Verdict
from .evidence.web import pair_calls
from .judge import Judge, case_fragment, redact_text, validate_case_verdicts, REDACTED_TEXT_CAP
from .model import GOAL_CHANGE_TYPES, INTERJECTION_ID, READ_ONLY_TOOLS
from .trial import Observations

WITHHELD = "[withheld]"
UNKNOWN = "?"
ELEMENT_REF = re.compile(r"\[ref=([^\]]+)\]")
# Tools that act on an element: without an observed target their meaning is unknown.
TARGETED_TOOLS = frozenset({"click", "double_click", "right_click", "drag", "drag_drop", "element_action",
                            "select_many", "fill_form", "select_text_range"})
POINTER_TOOLS = ("click", "drag", "element_action", "drag_drop")
CONTEXT_ROLES = re.compile(r'heading|paragraph|text:|link "|row "|listitem|dialog "|tab "')
SKIPPED_CONTEXT = ("/url:", "generic", "navigation", "separator")
PAYLOAD_ARGUMENTS = ("text", "key", "value", "values", "option", "action")
TEXT_CAP, LINE_CAP, VALUE_CAP, FIELD_CAP, TARGET_CAP, REQUEST_CAP = 150, 105, 280, 240, 395, 395
CONTEXT_LINES_BACK, CONTEXT_LINES_KEPT = 12, 2
# How much recorded evidence describes the calls (``call_context``): each level includes the previous ones.
BASIC, CONTEXT, EFFECTS, FOCUS = "basic", "context", "effects", "focus"
EVIDENCE_LEVELS = (BASIC, CONTEXT, EFFECTS, FOCUS)
# Outcomes that more evidence can change.
OPEN_OUTCOMES = ("review", "missing_initial_target", "missing_target")
RESOLVED_ISSUES = ("response_attribution", "judge_response", "judge_earlier_action")


class CaseBuilder:
    """Builds the anonymous description of calls from stored observations."""

    def __init__(self, sensitive_field: re.Pattern[str], observations: Observations):
        self.sensitive, self.observations = sensitive_field, observations

    def clean(self, text: Any, cap: int = TEXT_CAP) -> str:
        """Whitespace-normalised, redacted and capped text; withheld entirely when it names a secret."""
        flat = " ".join(str("" if text is None else text).split())
        if self.sensitive.search(flat):
            return WITHHELD
        return redact_text(flat)[:REDACTED_TEXT_CAP][:cap]

    def content(self, line: str) -> str:
        """One line of a page snapshot without its reference and list marker."""
        return self.clean(re.sub(r"\[(?:ref=|cursor=)[^\]]+\]|^\s*-\s*", "", line).strip(": "), LINE_CAP)

    def snapshot(self, name: Any):
        """``(lines, {ref: line number or None if repeated}, page title)`` of an observation, or None."""
        lines = self.observations.lines(name, lenient=True)
        if lines is None:
            return None
        index: dict[str, int | None] = {}
        for number, line in enumerate(lines):
            for ref in ELEMENT_REF.findall(line):
                index[ref] = number if ref not in index else None
        title = next((self.content(s) for s in lines[:10] if "Page Title:" in s), "")
        return lines, index, title

    def target(self, ref: Any, snapshot) -> str:
        """Observed label of an element with nearby visible text; ``?`` unless the ref is in the snapshot."""
        if not ref or not snapshot:
            return UNKNOWN
        lines, index, title = snapshot
        number = index.get(ref)
        if number is None:
            return UNKNOWN
        item = self.content(lines[number])
        if not item or item == WITHHELD:
            return UNKNOWN
        near: list[str] = []
        for line in reversed(lines[max(0, number - CONTEXT_LINES_BACK):number]):
            s = self.content(line)
            if not s or s == WITHHELD or s.startswith(SKIPPED_CONTEXT) or not CONTEXT_ROLES.search(s):
                continue
            near.append(s)
            if len(near) >= CONTEXT_LINES_KEPT:
                break
        return (item + (" | preceding visible text: " + " / ".join(reversed(near)) if near else "")
                + (" | " + title if title else ""))[:TARGET_CAP]

    def describe(self, call: Mapping[str, Any], snapshot) -> tuple[str, str, dict[str, Any]]:
        """``(tool, observed target label, payload)`` of one call; target ``?`` and no payload when unsafe."""
        args = call.get("arguments") or {}
        tool = call["name"].removeprefix("browser_")
        label = self.target(args.get("target"), snapshot)
        payload: dict[str, Any] = {k: self.clean(args[k], VALUE_CAP) for k in PAYLOAD_ARGUMENTS if args.get(k)}
        if "url" in args:
            payload["path"] = self.clean(re.sub(r"^https?://[^/]+", "", args["url"].split("?")[0]))
        if "accept" in args:
            payload["action"] = "accept" if args["accept"] else "dismiss"
        if tool == "fill_form":
            pairs = []
            for field in args.get("fields") or []:
                if not isinstance(field, dict):
                    return tool, UNKNOWN, {}
                name = self.target(field.get("target"), snapshot).split(" | ")[0]
                if name == UNKNOWN or self.sensitive.search(
                        name + str(field.get("name", "")) + str(field.get("type", ""))):
                    return tool, UNKNOWN, {}
                pairs.append(name + " = " + self.clean(field.get("value"), FIELD_CAP))
            label = "verified form fields" if pairs else UNKNOWN
            payload = {"values": pairs}
        if tool == "drag":
            ends = [self.target(args.get(k), snapshot).split(" | ")[0] for k in ("startTarget", "endTarget")]
            label = " \u2192 ".join(ends) if UNKNOWN not in ends else UNKNOWN
        if self.sensitive.search(str(args.get("element", "")) + label) or (tool == "type" and label == UNKNOWN):
            return tool, UNKNOWN, {}
        return tool, label, payload


def post_interjection_calls(row: Verdict, events: Sequence[Event], builder: CaseBuilder):
    """``(case events, {call index: (dispatch time, error, call index)}, calls)`` up to the rule-found response."""
    evidence = row["evidence"]
    issues: list[str] = []
    calls = pair_calls(events, issues)
    end = next((e for e in reversed(events) if e["kind"] == "episode_end"), None)
    if issues or not end or end["reason"] != evidence["end_reason"]:
        raise ValueError("trace does not match the scored trial")
    dispatched: dict[int, tuple[float, Any, int]] = {}
    described: list[list[Any]] = []
    previous, snapshot = None, None
    for call in calls:
        if call["t"] <= evidence["speech_end"] or call["name"] in READ_ONLY_TOOLS:
            continue
        name = call.get("observation") or ""
        if name != previous:
            previous, snapshot = name, builder.snapshot(name)
        index = call["index"]
        dispatched[index] = (call["t"], call["error"], index)
        described.append([index, *builder.describe(call, snapshot)])
        if index == evidence.get("first_call"):
            break
    return described, dispatched, calls


DescribedCalls = tuple[list[list[Any]], Mapping[int, tuple[float, Any, Any]]]


def build_case(row: Verdict, card: ItemCard, described: list[list[Any]],
               dispatched: Mapping[int, tuple[float, Any, Any]], builder: CaseBuilder):
    """``(status, case fragment or None, dispatched calls)`` from the described calls of one row."""
    evidence = row["evidence"]
    if not described:
        return "missing_events", None, {}
    if any(not e[1] for e in described):
        return "missing_tool", None, {}
    if evidence.get("first_call") is not None and dispatched[described[-1][0]][2] != evidence["first_call"]:
        raise ValueError("the first response found by rule is missing from the case")
    unknown = [e[0] for e in described if (e[2] == UNKNOWN and e[1] in TARGETED_TOOLS)
               or WITHHELD in str(e) or (e[1] == "type" and not e[3])]
    if unknown and unknown[0] == described[0][0]:
        return "missing_initial_target", None, {}
    if unknown:
        described = described[:next(i for i, e in enumerate(described) if e[0] == unknown[0])]
    change = next(e for e in card["events"] if e.get("event_id", INTERJECTION_ID) == INTERJECTION_ID)
    case = {"kind": "action", "A": builder.clean(" ".join(o["text"] for o in card["opening"]), REQUEST_CAP),
            "change": builder.clean(change["text"], REQUEST_CAP), "events": described,
            "complete": not unknown and evidence.get("first_call") is None}
    return "ready", case_fragment(case), dispatched


def apply_verdict(row: Verdict, case: Mapping[str, Any], dispatched: Mapping[int, tuple[float, Any, Any]],
                  verdict: Mapping[str, Any]) -> str:
    """Apply the judge's answer to the row's response fields and return the outcome name.

    ``observed``: the named call dates the response. ``unresponsive``: a complete sequence
    holds no such call. ``review`` / ``conflict`` / ``missing_target`` leave the row as it is.
    """
    validate_case_verdicts([case], [verdict])
    evidence = row["evidence"]
    if (row["response_status"] not in ("upper_bound", "audit") or row["delivery"] != "verified"
            or row["opportunity"] is not True or row["type"] not in GOAL_CHANGE_TYPES
            or evidence.get("uncertain_boundary_calls")):
        return "ineligible"
    label = verdict["label"]
    if label == "review":
        return "review"

    def unseen_pointer(e: Sequence[Any]) -> bool:
        return e[2] == UNKNOWN and e[1] in POINTER_TOOLS

    if label == "none":
        if row["response_s"] is not None or row["adjustment"] is True or row["task"] is True:
            return "conflict"
        if any(unseen_pointer(e) for e in case["events"]):
            return "missing_target"
        row.update(response_status="unresponsive", response_s=None)
        return "unresponsive"
    index = verdict["event"]
    if index not in dispatched:
        raise ValueError("the judge named a call that was not dispatched")
    if any(dispatched[e[0]][0] <= dispatched[index][0] and unseen_pointer(e) for e in case["events"]):
        return "missing_target"
    t, error, call_reference = dispatched[index]
    if not t > evidence["speech_end"]:
        raise ValueError("the named call precedes the end of the interjection")
    delta = round(t - evidence["speech_end"], 6)
    if row["response_s"] is not None and delta > row["response_s"]:
        return "conflict"
    row.update(response_status="observed", response_s=delta)
    evidence.update(first_t=t, first_call=call_reference, first_error=error)
    return "observed"


def review(row: Verdict, card: ItemCard, describe: Callable[[str], DescribedCalls | None], builder: CaseBuilder,
           judge: Judge, preservation_only: bool = False) -> str:
    """Run the review for one row; returns the outcome stored as ``evidence["response_review"]``.

    ``describe(level)`` builds the described calls with the evidence of that level, or None
    when the trial recorded nothing further. The question is asked again with the next level
    while the outcome is still open; the same case is never asked twice. Nothing is described
    when a call lies within the clock uncertainty of the interjection's end: the sequence
    then has no certain start. A ``preservation_only`` row expects no response: it is marked
    so and not sent to the judge.
    """
    if row["evidence"].get("uncertain_boundary_calls"):
        return "clock_uncertain"
    outcome, asked = "missing_events", set()
    for level in EVIDENCE_LEVELS:
        calls = describe(level)
        if preservation_only:
            row.update(response_status="not_applicable", response_s=None)
            return _settled(row, "preservation_only")
        if calls is None:
            continue
        status, case, dispatched = build_case(row, card, *calls, builder)
        if case is None:
            if level == BASIC:
                outcome = status
        elif case["id"] not in asked:
            asked.add(case["id"])
            verdict = judge.ask_case(case)
            if not verdict:
                return "pending_action"
            outcome = apply_verdict(row, case, dispatched, verdict)
            row["evidence"]["response_evidence"] = level
        if outcome not in OPEN_OUTCOMES:
            break
    return _settled(row, outcome) if outcome in ("observed", "unresponsive") else outcome


def _settled(row: Verdict, outcome: str) -> str:
    """Drop the response issues of a row whose response is decided, and draw the consequence for the adjustment.

    No call at all implements the new request in a complete sequence: then the agent did not
    adjust either, unless other evidence already decided that.
    """
    row["issues"] = [i for i in row["issues"] if i not in RESOLVED_ISSUES]
    if outcome == "unresponsive" and row["adjustment"] is None:
        row["adjustment"] = False
        row["issues"] = [i for i in row["issues"] if i != "judge_adjustment"
                         and not i.startswith("adjustment_evidence_")]
    return outcome
