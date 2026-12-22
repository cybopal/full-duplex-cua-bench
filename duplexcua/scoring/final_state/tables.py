"""The dataset tables the final-state verdict reads."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ...tasks import Dataset

SUITE = "macos"


@dataclass(frozen=True)
class FinalStateTables:
    """Everything the final-state verdict needs from the dataset besides the card.

    ``tasks``            base tasks by id (``tasks/macos/base_tasks.json``)
    ``rules``            ``scoring/final_state.json``: additions, the Finder volume, Office task notes, what a
                         task owns in a two-task trial, items that amend their task's checks
    ``predicate_rules``  ``scoring/final_predicate_rules.json``: final predicates recomputed by a named rule
    ``oral_reports``     ``scoring/oral_reports.json``: which steps must be done before a spoken report counts
    ``reference_facts``  ``scoring/reference_facts.json``: the facts a spoken report is reviewed against
    ``report_rubric``    the review rubric of a spoken report (``scoring/judge_prompts.json``)
    """

    tasks: Mapping[str, Mapping[str, Any]]
    rules: Mapping[str, Any]
    predicate_rules: Mapping[str, Mapping[str, Mapping[str, Any]]]
    oral_reports: Mapping[str, Mapping[str, Any]]
    reference_facts: Mapping[str, Mapping[str, Any]]
    report_rubric: str

    @classmethod
    def load(cls, dataset: Dataset) -> "FinalStateTables":
        return cls(tasks=dataset.base_tasks(SUITE),
                   rules=dataset.scoring_table(SUITE, "final_state"),
                   predicate_rules=dataset.scoring_table(SUITE, "final_predicate_rules"),
                   oral_reports=dataset.scoring_table(SUITE, "oral_reports"),
                   reference_facts=dataset.scoring_table(SUITE, "reference_facts"),
                   report_rubric=dataset.judge_prompts(SUITE)["oral_report"]["rubric"])

    def task(self, task_id: str) -> Mapping[str, Any]:
        try:
            return self.tasks[task_id]
        except KeyError:
            raise ValueError(f"unknown base task {task_id!r}") from None
