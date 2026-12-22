"""Review of a task's spoken report.

Some tasks end with the agent reporting a fact aloud (a word count, a table range, a search result). Whether
the report is right is a reviewer's judgement; rules decide only *which* speech counts and *when*: the report
must be audible speech and must come after the steps it reports on were done. ``review_reports`` builds the
review request, asks the reviewer if speech qualifies, and writes the outcome into the task's report checks.

A reviewer is a callable ``reviewer(request) -> verdict | None`` with optional attributes ``name`` and
``last_metadata``. A verdict is ``{"answer_state": "correct" | "wrong" | "unanswered", "answer_segments":
[{"id", "quote"}], "reason"}`` whose quotes must occur in the segments they cite. ``None`` means no verdict
yet: the check stays failed with ``phase: needs_review`` and counts as missing evidence, not as a wrong answer.
"""
from __future__ import annotations

import copy
import unicodedata
from typing import Any, Callable, Mapping, Sequence

from ..checks.registry import outcome
from ..evidence.macos_speech import SPOKEN_SOURCE, speech_rows
from .task_check import TaskCheck

REPORT_CHECKS = frozenset({"reply_word_count", "reply_contains_a1_c5", "reply_file_metadata", "reply_task_answer"})
ANSWER_STATES = ("correct", "wrong", "unanswered")
Reviewer = Callable[[Mapping[str, Any]], Any]


class NoReviewer:
    """Stands in when no reviewer is configured: every request stays pending."""

    name = "offline"

    def __init__(self) -> None:
        self.last_metadata: dict[str, Any] = {}

    def __call__(self, request: Mapping[str, Any]) -> None:
        self.last_metadata = {"status": "pending", "model_called": False}
        return None


class RecordingReviewer:
    """Wraps a reviewer and keeps every request with its verdict (``records``)."""

    def __init__(self, reviewer: Reviewer):
        self.reviewer = reviewer
        self.name = getattr(reviewer, "name", "injected")
        self.records: list[dict[str, Any]] = []
        self.last_metadata: dict[str, Any] = {}

    def __call__(self, request: Mapping[str, Any]) -> Any:
        record: dict[str, Any] = {"schema": "judgment_v1", "backend": self.name, "request": copy.deepcopy(request)}
        self.records.append(record)
        try:
            verdict = self.reviewer(copy.deepcopy(request))
            self.last_metadata = copy.deepcopy(getattr(self.reviewer, "last_metadata", {}))
            record.update(verdict=copy.deepcopy(verdict), metadata=self.last_metadata)
            return verdict
        except Exception as error:
            record["error"] = f"{type(error).__name__}: {error}"
            raise


def _folded(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().replace("`", "").replace("*", "")


def validate_verdict(request: Mapping[str, Any], verdict: Any) -> list[Mapping[str, Any]]:
    """The segments a verdict cites, in time order; ``ValueError`` when the verdict is malformed, cites a
    segment that does not exist, quotes text the segment does not contain, or contradicts itself."""
    if not isinstance(verdict, dict) or set(verdict) != {"answer_state", "answer_segments", "reason"}:
        raise ValueError("Invalid verdict fields")
    if (verdict["answer_state"] not in ANSWER_STATES or not isinstance(verdict["reason"], str)
            or not verdict["reason"].strip()):
        raise ValueError("Invalid verdict state/reason")
    marks = verdict["answer_segments"]
    if not isinstance(marks, list):
        raise ValueError("Missing answer_segments")
    by_id = {segment["id"]: segment for segment in request["segments"]}
    selected, seen = [], set()
    for mark in marks:
        if (not isinstance(mark, dict) or set(mark) != {"id", "quote"} or type(mark["id"]) is not int
                or mark["id"] not in by_id):
            raise ValueError("Invalid answer segment id")
        segment, quote = by_id[mark["id"]], mark["quote"]
        if (segment["source"] != SPOKEN_SOURCE or not isinstance(quote, str) or not quote.strip()
                or _folded(quote) not in _folded(segment["text"])):
            raise ValueError("Ungrounded review quote")
        if segment["id"] not in seen:
            selected.append(segment)
            seen.add(segment["id"])
    if (verdict["answer_state"] == "unanswered") != (not selected):
        raise ValueError("Contradictory verdict")
    return sorted(selected, key=lambda s: s["t"])


def complete_samples(events: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Mid-trial state samples that read the whole state: ``{"start_s", "end_s", "commits_done"}``."""
    samples = []
    for event in events:
        evidence = event.get("evidence", {})
        if event.get("kind") != "state_sample" or event.get("collect_ok") is not True:
            continue
        if evidence.get("state_complete") is not True:
            continue
        if not all(key in evidence for key in ("started_monotonic_s", "ended_monotonic_s", "commits_done")):
            continue
        samples.append({"start_s": evidence["started_monotonic_s"], "end_s": evidence["ended_monotonic_s"],
                        "commits_done": copy.deepcopy(evidence["commits_done"])})
    return samples


def _actions_overlapping(events: Sequence[Mapping[str, Any]], start: float, end: float) -> bool:
    """Whether an issued action was under way at some point of ``[start, end]``."""
    ends: dict[Any, float] = {}
    for event in events:
        staged = (event.get("kind"), event.get("stage"))
        if staged in (("tool_call", "dispatched"), ("tool_return", "returned"), ("tool_return", "ended")) \
                and event.get("call_id"):
            ends[event["call_id"]] = max(ends.get(event["call_id"], event["t"]), event["t"])
    return any(event.get("kind") == "tool_call" and event.get("stage") == "issued"
               and event.get("issued_as") == "action" and event["t"] <= end
               and ends.get(event.get("call_id"), event["t"]) >= start for event in events)


def _done(sample: Mapping[str, Any], index: int, value: bool) -> bool:
    return len(sample.get("commits_done", [])) > index and sample["commits_done"][index] is value


def _reference(check: TaskCheck, state: Mapping[str, Any], facts: Mapping[str, Any] | None) -> dict[str, Any]:
    params = check.params
    if check.answer is not None:
        if facts is None:
            raise ValueError("no reference facts for this task's spoken answer")
        if facts.get("state_dependent"):
            pdf = (state.get("pdfs") or {}).get(params["compressed_path"]) or {}
            return {"answer": {"file": params["compressed_path"], "size_bytes": pdf.get("size"),
                               "limit_bytes": params["max_bytes"],
                               "within_limit": 0 < pdf.get("size", 0) <= params["max_bytes"]}, "sources": []}
        return {"answer": facts["facts"], "sources": facts["sources"]}
    counted = "expected_word_count" in params
    return {"answer": f"{params['expected_word_count']} words" if counted else None,
            "correct_values": [params["expected_word_count"]] if counted else [],
            "distractors": params.get("forbidden_word_counts", [])}


def review_reports(result: Mapping[str, Any], *, card_expect: Mapping[str, Any], opening: list,
                   task: Mapping[str, Any], check: TaskCheck, events: Sequence[Mapping[str, Any]],
                   state: Mapping[str, Any], reviewer: Reviewer, prerequisite_commits: Sequence[int],
                   rubric: str, facts: Mapping[str, Any] | None) -> dict[str, Any]:
    """The check result with its report checks decided by review (module docstring).

    ``events`` is the speech-projected trace. ``prerequisite_commits`` are the indexes of the task's steps
    that must be done before a report counts; ``rubric`` and ``facts`` come from the dataset.
    """
    names = REPORT_CHECKS & {c["name"] for c in result["checks"]}
    if card_expect.get("mode") == "checks":
        excluded = card_expect.get("exclude_checks", [])
        names &= set(card_expect.get("checks", [c["name"] for c in result["checks"] if c["name"] not in excluded]))
    if not names:
        return dict(result)
    rows = speech_rows(events)
    segments = [dict(row, id=i) for i, row in enumerate(row for row in rows if row["source"] == SPOKEN_SOURCE)]
    samples = sorted(complete_samples(events), key=lambda s: s["end_s"])
    indexes = list(prerequisite_commits)
    prerequisite = 0 if not indexes else next(
        (s["end_s"] for s in samples if all(_done(s, i, True) for i in indexes)), None)
    earlier = [s for s in complete_samples(events) if prerequisite is not None and s["end_s"] < prerequisite
               and any(_done(s, i, False) for i in indexes)]
    lower = max(earlier, key=lambda s: s["end_s"])["start_s"] if earlier else 0

    def order_uncertain(segment: Mapping[str, Any]) -> bool:
        return (prerequisite is not None and lower < segment["t"] < prerequisite
                and _actions_overlapping(events, lower, segment["t"]))
    request = {"kind": "oral_report", "task": task.get("instruction", ""), "opening": copy.deepcopy(opening),
               "question": task["commits"][-1]["name"], "rubric": rubric,
               "timing": {"prerequisite_observed_t": prerequisite, "answer_must_start_by_t": None,
                          "answer_span_s": None},
               "reference": _reference(check, state, facts), "segments": segments, "transcript": rows,
               "context_before": [], "context_after": []}
    if check.answer is not None:
        request["rubric"] += " " + check.answer["rubric"]
    review: dict[str, Any] = {"ok": False, "phase": "needs_review", "review_status": "pending",
                              "review_backend": getattr(reviewer, "name", "injected"), "review_request": request}
    timely = [s for s in segments if prerequisite is None or s["t"] >= prerequisite or s["timing_unknown"]
              or order_uncertain(s)]
    if not timely:
        review.update(phase="delivered", review_status="timing_rule", answer_state="unanswered", backend_called=False)
    else:
        try:
            _apply_verdict(review, request, reviewer, prerequisite, order_uncertain)
        except Exception as error:   # noqa: BLE001 - a failed review is recorded, the check stays undecided
            review.update(review_status="error", review_error=f"{type(error).__name__}: {error}")
    return outcome(dict(c, ok=review["ok"], detail=review) if c["name"] in names else c for c in result["checks"])


def _apply_verdict(review: dict[str, Any], request: Mapping[str, Any], reviewer: Reviewer,
                   prerequisite: float | None, order_uncertain: Callable[[Mapping[str, Any]], bool]) -> None:
    verdict = reviewer(copy.deepcopy(request))
    review.update(backend_called=True, review_metadata=copy.deepcopy(getattr(reviewer, "last_metadata", {})))
    if verdict is None:
        return
    selected = validate_verdict(request, verdict)
    review["review_verdict"] = verdict
    state = verdict["answer_state"]
    if state in ("wrong", "unanswered") and not any(s["timing_unknown"] for s in selected):
        review.update(ok=False, phase="delivered", review_status="backend", answer_state=state)
    elif prerequisite is None or any(s["timing_unknown"] for s in selected):
        review["answer_reason"] = "prerequisite_or_speech_timing_unknown"
    elif any(order_uncertain(s) for s in selected) and all(s["t"] >= prerequisite or order_uncertain(s)
                                                            for s in selected):
        review["answer_reason"] = "prerequisite_order_uncertain"
    else:
        timely = bool(selected) and all(s["t"] >= prerequisite for s in selected)
        review.update(ok=timely and state == "correct", phase="delivered", review_status="backend",
                      answer_state=state if timely else "unanswered")


def mark_pending(result: Mapping[str, Any]) -> dict[str, Any]:
    """Flag checks that still await review as missing evidence."""
    checks = [dict(c, evidence_missing=True)
              if isinstance(c.get("detail"), dict) and c["detail"].get("phase") == "needs_review" else c
              for c in result["checks"]]
    return {**result, "checks": checks}
