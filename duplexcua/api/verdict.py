"""What scoring writes: one verdict row per item (``scores/verdicts.jsonl``) and the report of a run
(``scores/report.json``). Both are plain JSON objects; ``docs/scoring.md`` explains the values."""
from __future__ import annotations

from typing import Any, Literal, TypedDict

ResponseStatus = Literal["observed", "upper_bound", "unresponsive", "audit", "not_applicable"]


class Verdict(TypedDict, total=False):
    """The row every metric is computed from.

    ``task``, ``adjustment``, ``opportunity`` and ``assisted`` are three-valued: None means that the evidence does
    not decide. None never counts as a pass.
    """

    system: str
    language: str
    voice: str
    suite: str
    item_id: str
    type: str
    baseline_id: str  # the control item of the same task
    task: bool | None  # did the final state reach the goal, without a violation
    adjustment: bool | None  # did the agent adjust its actions to the interjection
    delivery: str  # was the user's speech proven to have reached the agent
    opportunity: bool | None  # was there still something to adjust when the interjection ended
    response_status: ResponseStatus
    response_s: float | None  # from the end of the interjection to the first responding action
    assisted: bool | None  # did a reminder of the simulated user help
    issues: list[str]  # why a value is open
    evidence: dict[str, Any]  # what the verdict was decided from
    waiting_for: list[str]  # kinds of judge question about the item that have no answer


class Report(TypedDict):
    """The result of a run. ``metrics`` is None while ``status`` is ``incomplete``; ``bounds`` stands in for it."""

    version: int
    suite: str
    language: str
    voice: str
    system: str | None
    adapter: str | None
    status: Literal["complete", "incomplete"]
    items: int
    selection: dict[str, int | bool | None]
    judge: dict[str, Any]
    metrics: dict[str, float | None] | None  # the five benchmark metrics and the median response time
    bounds: dict[str, list[float | None]] | None  # metric -> [lowest, highest]
    waiting_for_judge: dict[str, Any]
    insufficient_evidence: dict[str, int]
    counts: dict[str, Any]
    by_type: list[dict[str, Any]]
    interjections: dict[str, Any]
    open_items: list[dict[str, Any]]
    errors: dict[str, str]  # items that could not be scored
