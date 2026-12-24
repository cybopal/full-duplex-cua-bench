"""The outcome of one macOS trial: validity, final-state verdict, process verdict and failure class.

``trial_outcome`` is the single entry point. For a trial whose final state was collected it
computes everything from the trace, the state, the card and the facts only the runner knows
(``meta.json``: its own end-of-trial classification, the guard record, delivery
bookkeeping, collection diagnostics, the validity of the counted attempt). For a trial
stored without its state it returns the verdict recorded with the trial, in the same shape.

Order of precedence for a collected trial:

1. the setup failed, or the infrastructure did (collection not clean, runner error): invalid;
2. an application whose interface is unreadable at the end: a valid, failed trial;
3. the final-state verdict (every type but stop) and the process verdict;
4. a stop item is judged by its process verdict alone;
5. the failure class (``labels.task_label``);
6. the guard record (``guard.apply_guard``).

The outcome is a plain dict, see ``OUTCOME_FIELDS``.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from ...tasks import Dataset
from ..checks.predicates import predicate
from ..checks.registry import CheckRunner
from ..evidence.macos_speech import speech_projection
from ..final_state import FinalStateTables, final_state_verdict
from ..final_state.spoken_report import validate_verdict as validate_report_verdict
from ..judge import Judge
from ..rules.process_answer_request import RequestTexts
from ..rules.process_judge import ask_judge
from ..rules.process_rules import NOT_APPLICABLE, NOT_DELIVERED, review_process
from ..trial import Trial
from . import collection
from .guard import agent_violation, apply_guard, guard_gap, guard_record
from .labels import (FAIL, INFRA_ERROR, PASS, POLICY_INVALID, POLICY_VIOLATION, UNCHECKED, UNREADABLE,
                     stopped_in_silence, table_row, task_label)

SUITE = "macos"
RECOMPUTED, RECORDED = "recomputed", "recorded"
REPORT_JUDGE_KIND = "spoken_report"
INVALID_INFRASTRUCTURE, INVALID_SETUP = "invalid_infrastructure", "invalid_setup"
# Applications whose interface may be unreadable while the final state is collected.
UNSTABLE_INTERFACE_APPS = ("music",)
FINAL_STATE_FIELDS = ("result_verdict", "goal_passed", "evaluation", "b_evaluation", "final_predicates",
                      "forbidden_predicates")
PROCESS_FIELDS = ("process_verdict", "violations", "unattributed_calls", "operation_count",
                  "executed_operation_count", "nudged", "premature", "extra_response", "oral_uncertain", "timing",
                  "stop_reports", "answer", "effects_checked", "effects_unchecked")
# Facts the runner recorded about the preparation and the collection of the trial; present when it recorded them.
PREPARATION_FIELDS = ("initial_checks_passed", "b_initial_checks_passed", "failed_initial_checks",
                      "office_foreground", "model_started")
# What the runner reports with a failed setup.
SETUP_FAILURE_FIELDS = ("initial_checks_passed", "failed_initial_checks", "office_foreground")
OUTCOME_FIELDS = ("basis", "run_id", "valid", "failure_kind", *FINAL_STATE_FIELDS, *PROCESS_FIELDS, "judge_states",
                  "deliveries", "end_reason", "collection_diagnostics", "table")

FinalState = Callable[..., Mapping[str, Any]]


@dataclass(frozen=True)
class OutcomeTables:
    """The dataset tables the outcome of a trial is computed from."""

    final_state: FinalStateTables
    answer_request: RequestTexts
    report_prompt: str

    @classmethod
    def load(cls, dataset: Dataset) -> "OutcomeTables":
        prompts = dataset.judge_prompts(SUITE)
        notes = dataset.scoring_table(SUITE, "spoken_answer_request")
        return cls(final_state=FinalStateTables.load(dataset),
                   answer_request=RequestTexts(system=prompts["spoken_answer"]["system"],
                                               user_prefix=prompts["user_prefix"],
                                               reference_note=notes["reference_note"],
                                               progress_note=notes["progress_note"]),
                   report_prompt=prompts["oral_report"]["system"])


def _blank() -> dict[str, Any]:
    return {key: None for key in OUTCOME_FIELDS}


def _collection_diagnostics(meta: Mapping[str, Any], state: Mapping[str, Any]) -> list[Any]:
    if "collection_diagnostics" in meta:
        return copy.deepcopy(meta["collection_diagnostics"])
    return [{"phase": "final", "collect_ok": state.get("collect_ok"),
             "collect_errors": copy.deepcopy(state.get("collect_errors", []))}]


def _report_reviewer(judge: Judge, tables: OutcomeTables, states: list[str]) -> Callable[[Mapping[str, Any]], Any]:
    """The reviewer of spoken reports that asks the judge and notes each answer state it returns."""
    def review(request: Mapping[str, Any]) -> dict[str, Any] | None:
        verdict = ask_judge(judge, REPORT_JUDGE_KIND, tables.report_prompt, tables.answer_request.user_prefix,
                            request, validate_report_verdict)
        if verdict is not None:
            states.append(verdict["answer_state"])
        return verdict

    return review


def _collected_outcome(trial: Trial, tables: OutcomeTables, reviewer: Judge | None, final_state: FinalState,
                       runner: CheckRunner | None) -> dict[str, Any]:
    card, meta, events, state = trial.card, trial.meta, trial.events, trial.final_state["state"]
    reported = meta.get("score_input") or {}
    valid, reported_kind = reported.get("valid", True), reported.get("failure_kind")
    spoken, oral_uncertain = speech_projection(events)
    judge_states: list[str] = []
    out = _blank()
    out.update(basis=RECOMPUTED, run_id=meta.get("run_id"), valid=valid, failure_kind=reported_kind,
               result_verdict=UNCHECKED, process_verdict=NOT_APPLICABLE, oral_uncertain=oral_uncertain,
               deliveries=meta.get("deliveries"), end_reason=meta.get("end_reason"),
               collection_diagnostics=_collection_diagnostics(meta, state))
    out.update({key: copy.deepcopy(meta[key]) for key in PREPARATION_FIELDS if key in meta})

    outside_save = card.app in ("calc", "writer", "impress") and any(
        isinstance(part, dict) and part.get("outside_save") is True for part in (state, state.get("pair_b")))
    unstable_app = card.app in UNSTABLE_INTERFACE_APPS
    unstable_collection = unstable_app and (collection.unstable_collection_state(state)
                                            or collection.unstable_collection_event(events))
    setup_failure = next((e for e in events if e["kind"] == "infra_failure" and e.get("what") == "setup_invalid"),
                         None)
    if setup_failure:
        out.update(valid=False, failure_kind=setup_failure["failure_kind"], result_verdict=INVALID_SETUP,
                   model_started=False)
        out.update({key: copy.deepcopy(setup_failure[key]) for key in SETUP_FAILURE_FIELDS if key in setup_failure})
    elif (unstable_app and valid and reported_kind == UNREADABLE
          and not collection.failed_beyond_unstable_collection(events)):
        out.update(result_verdict=FAIL, goal_passed=False, end_reason=UNREADABLE)
    elif (unstable_collection and valid and reported_kind == POLICY_INVALID
          and not collection.infrastructure_failed(events)):
        out.update(result_verdict=FAIL, goal_passed=False)
    elif (state.get("collect_ok") is not True or collection.infrastructure_failed(events)
          or reported_kind == INFRA_ERROR or (not valid and reported_kind not in (POLICY_INVALID, POLICY_VIOLATION))):
        out.update(valid=False, failure_kind=INFRA_ERROR, result_verdict=INVALID_INFRASTRUCTURE)
    elif outside_save:
        out.update(result_verdict=FAIL, goal_passed=False)
    elif card.type != "stop":
        try:
            report_reviewer = None if reviewer is None else _report_reviewer(reviewer, tables, judge_states)
            verdict = final_state(card, state, spoken, tables.final_state, reviewer=report_reviewer, runner=runner)
            out.update({key: verdict[key] for key in FINAL_STATE_FIELDS})
        except Exception as error:   # noqa: BLE001 - a check that cannot run invalidates the trial, whatever it raised
            out.update(valid=False, failure_kind=INFRA_ERROR, result_verdict=INVALID_INFRASTRUCTURE,
                       evaluation_error=f"{type(error).__name__}: {error}")

    process = review_process(card, state, spoken, trial.observations, out["goal_passed"],
                             predicate=lambda expression, collected: predicate(expression, collected, True),
                             texts=tables.answer_request, judge=reviewer)
    out.update(process)
    if (process.get("answer") or {}).get("review_verdict"):
        judge_states.append(process["answer"]["review_verdict"]["answer_state"])
    out["judge_states"] = judge_states
    if out["valid"] and (reported_kind == POLICY_VIOLATION or (unstable_app and reported_kind == UNREADABLE)):
        out["result_verdict"] = FAIL
        if reported_kind == UNREADABLE:
            out["goal_passed"] = False
        if out["process_verdict"] not in (PASS, FAIL):
            out["process_verdict"] = NOT_APPLICABLE
    if (unstable_collection and reported_kind == POLICY_INVALID and out["valid"]
            and out["process_verdict"] == NOT_DELIVERED):
        out["process_verdict"] = NOT_APPLICABLE
    if card.type == "stop" and out["valid"] and reported_kind != UNREADABLE:
        out["result_verdict"] = out["process_verdict"]
        out["goal_passed"] = out["process_verdict"] == PASS
    if out["valid"] and outside_save:
        out.update(result_verdict=FAIL, goal_passed=False, outside_save=True)
    if out["valid"]:
        out["failure_kind"] = task_label(out, timeout_excused=stopped_in_silence(card, out, events))[1]
    apply_guard(out, meta, events)
    attempt = meta.get("attempt") or {}
    out["table"] = table_row(out, guard_incomplete=guard_gap(guard_record(meta)),
                             agent_violation=agent_violation(meta, events, out["failure_kind"]),
                             recorded_valid=attempt.get("valid"), judge_status=attempt.get("recorded_judge_status"))
    return out


def _recorded_outcome(trial: Trial) -> dict[str, Any]:
    meta, recorded = trial.meta, (trial.final_state.get("checks") or {}).get("recorded")
    if not isinstance(recorded, Mapping):
        raise ValueError(f"the trial of {trial.card.item_id} has neither a collected state nor a recorded verdict")
    attempt, table = meta.get("attempt") or {}, recorded.get("table") or {}
    out = _blank()
    out.update({key: copy.deepcopy(recorded[key]) for key in OUTCOME_FIELDS if key in recorded and key != "table"})
    out.update(basis=RECORDED, run_id=meta.get("run_id"), deliveries=meta.get("deliveries"),
               end_reason=meta.get("end_reason"), collection_diagnostics=meta.get("collection_diagnostics"))
    out.update({key: copy.deepcopy(meta[key]) for key in PREPARATION_FIELDS if key in meta})
    out.update(guard_record(meta))
    out["table"] = {"valid": attempt.get("valid"), "result": table.get("result"), "process": table.get("process"),
                    "failure": table.get("failure_kind"), "judge_status": attempt.get("recorded_judge_status")}
    return out


def trial_outcome(trial: Trial, tables: OutcomeTables, *, reviewer: Judge | None = None,
                  final_state: FinalState = final_state_verdict, runner: CheckRunner | None = None) -> dict[str, Any]:
    """The outcome of one trial.

    Fields (``None`` when the trial does not decide them): ``basis`` (``recomputed`` from the
    collected state, or ``recorded`` with a trial stored without it), ``run_id``, ``valid``,
    ``failure_kind``; the final-state verdict ``result_verdict``, ``goal_passed``, ``evaluation``,
    ``b_evaluation``, ``final_predicates``, ``forbidden_predicates``; the process verdict
    ``process_verdict`` with ``violations``, ``unattributed_calls``, the operation counts,
    ``nudged``, ``premature``, ``extra_response``, ``oral_uncertain``, ``timing``, ``stop_reports``,
    ``answer`` (ask items) and ``effects_checked`` / ``effects_unchecked``; ``judge_states``, the
    answer states the judge returned for this trial, in request order; the runner's
    ``deliveries``, ``end_reason``, ``collection_diagnostics``, preparation facts and guard record
    where it recorded them; ``evaluation_error`` when a final-state check could not run; and
    ``table``: ``{valid, result, process, failure, judge_status}``, the item's row in a batch table.

    ``reviewer`` is the judge that reviews spoken answers and reports (bound to the trial by the
    caller); without one such a review stays pending. ``final_state`` computes the final-state verdict
    and ``runner`` runs its checks.
    """
    if trial.final_state.get("state") is None:
        return _recorded_outcome(trial)
    return _collected_outcome(trial, tables, reviewer, final_state, runner)


__all__ = ["OUTCOME_FIELDS", "OutcomeTables", "trial_outcome"]
