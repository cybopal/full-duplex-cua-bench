"""The final-state verdict of a macOS trial: did the collected state reach the goal of the card?

``final_state_verdict`` combines, in this order:

1. the card's final expectations (``contract``): for goal-changing item types the card's own or its
   voice-specific block, for the other types none beyond the base task;
2. the base task's checks (``checks.registry``) on the collected state, with the card's parameter override,
   seen through the task's state view (``office``, ``finder_volume``) and, when two tasks share the trial,
   through each task's own scope (``pair_scope``);
3. amendments: an allowed addition (``additions``), the review of a spoken report (``spoken_report``), the
   card's selection of checks (``evaluation.select_checks``), the item's own checks (``amendments``);
4. the second task of a switch or insert item, checked on its own collection;
5. the card's named predicates (``checks.predicates``), some recomputed with tiered text comparison
   (``predicate_rules``);
6. the verdict: ``fail`` when something is known to be wrong, ``unchecked`` when evidence is missing and
   nothing is known to be wrong, else ``pass``.
"""
from __future__ import annotations

import copy
from typing import Any, Mapping, Sequence

from ...api import ItemCard
from ...matching.text_tiers import MACOS_RULES, text_equal
from ..checks.predicates import leaves, predicate
from ..checks.registry import CheckRunner, RegistryRunner, outcome
from ..evidence.macos_speech import speech_projection, spoken_reply
from . import office
from .additions import evaluate_with_addition
from .amendments import amended
from .contract import FinalContract, final_contract, validate_additions
from .evaluation import evaluate, select_checks, with_joint_contacts_audit
from .finder_volume import with_volume_facts
from .pair_scope import own_scope
from .predicate_rules import apply_rules
from .spoken_report import NoReviewer, RecordingReviewer, Reviewer, mark_pending, review_reports
from .tables import FinalStateTables
from .task_check import TaskCheck

__all__ = ["FinalStateTables", "final_state_verdict"]

# Parameters of the first task that govern the joint contact database audit of an insert item.
JOINT_AUDIT_OWN_PARAMETERS = ("task_id", "text_tiers")
_SECOND_PATH_OPERATORS = ("eq_path", "eq_path_append", "tree_equal")


def _side(task: Mapping[str, Any], check: TaskCheck, task_id: str, tables: FinalStateTables) -> dict[str, Any]:
    return {"app": task["app"], "params": check.params, "workspace": task.get("collect", {}).get("workspace"),
            "notes": tables.rules["pair_scopes"]["tasks"].get(task_id, {})}


def _state_view(state: Mapping[str, Any], task: Mapping[str, Any], task_id: str, check: TaskCheck,
                tables: FinalStateTables) -> dict:
    if task["app"] == "finder":
        return with_volume_facts(state, tables.rules["finder_volume"])
    if task["app"] in office.OFFICE_APPS:
        return office.office_view(state, check.params, task.get("collect", {}).get("workspace", ""),
                                  tables.rules["office"].get(task_id, {}))
    return copy.deepcopy(dict(state))


def _predicate_values(names: Sequence[str], contract: FinalContract, state: Mapping[str, Any]) -> dict:
    for name in names:
        for leaf in leaves(contract.predicates[name]):
            for path in (leaf["path"], leaf["value"] if leaf["op"] in _SECOND_PATH_OPERATORS else []):
                if path[:1] == ["office"] and path[1:2] and path[1] not in office.OFFICE_FACTS:
                    raise ValueError(f"predicate {name!r} reads office.{path[1]}, which is not derived")
    return {name: predicate(contract.predicates[name], state, True) for name in names}


def _verdict(result: Mapping[str, Any], finals: Mapping[str, Any], forbidden: Mapping[str, Any]) -> tuple[str, bool]:
    checks = result.get("checks", [])
    unknown = (any(v is None for v in [*finals.values(), *forbidden.values()])
               or any(c.get("evidence_missing") for c in checks))
    wrong = any(v is False for v in finals.values()) or any(v is True for v in forbidden.values())
    known_failure = wrong or any(c.get("ok") is False and not c.get("evidence_missing") for c in checks)
    if not result["passed"] and not unknown:
        known_failure = True
    passed = bool(result["passed"]) and not wrong and not unknown
    return ("fail" if known_failure else "unchecked" if unknown else "pass" if passed else "fail"), passed


def final_state_verdict(card: ItemCard, state: Mapping[str, Any], events: Sequence[Mapping[str, Any]],
                        tables: FinalStateTables, *, reviewer: Reviewer | None = None,
                        runner: CheckRunner | None = None) -> dict[str, Any]:
    """Judge the collected final state of one trial against its card.

    ``state`` is the collected state (``final_state.json``'s ``state``), ``events`` the trial's trace events.
    ``reviewer`` decides spoken reports (``spoken_report``); without one they stay pending. ``runner`` runs
    check specifications; the default knows the registered check functions only.

    Returns ``result_verdict`` (``pass``, ``fail`` or ``unchecked``), ``goal_passed``, ``evaluation``
    (``{"passed", "checks"}``), ``b_evaluation`` (the second task of a switch or insert item, else None),
    ``final_predicates`` and ``forbidden_predicates`` (``{name: True | False | None}``), ``pair_scopes`` (what
    each task's view left out) and ``judgments`` (review requests with their verdicts).

    Raises when the card, the dataset or the state cannot be scored at all (an unknown check or parameter, a
    disallowed addition, a failed collection of the second task); the trial is then not a model failure.
    """
    runner = runner if runner is not None else RegistryRunner()
    task_id = card["task_id"]
    task = tables.task(task_id)
    validate_additions(card, tables.rules["additions"]["tasks"])
    contract = final_contract(card)
    projected, _ = speech_projection(events)
    reply = spoken_reply(projected)
    base_check = TaskCheck.of(task)
    check = base_check.overridden(contract.override) if contract.goal_changing else base_check
    state = _state_view(state, task, task_id, check, tables)
    evaluation_state: Mapping[str, Any] = state
    pair_scopes: dict[str, Any] = {}
    other_task = other_check = other_state = None
    joint_changes: list | None = None
    if contract.pair:
        other_id = contract.expect["to_task"]
        other_task = tables.task(other_id)
        other_check = TaskCheck.of(other_task)
        other_state = state.get("pair_b", {})
        if isinstance(state.get("initial", {}).get("pair_b"), dict):
            own, other = _side(task, check, task_id, tables), _side(other_task, other_check, other_id, tables)
            rules = tables.rules["pair_scopes"]
            evaluation_state, pair_scopes["a"] = own_scope(state, own, other, rules)
            other_state, pair_scopes["b"] = own_scope(other_state, other, own, rules)
            if task["app"] == other_task["app"] == "contacts":
                joint_changes = list(check.params.get("changes", [])) + list(other_check.params.get("changes", []))
                pair_scopes["contacts_joint_db_audit"] = {
                    "sides": ["a", "b"] if contract.item_type == "insert" else ["b"],
                    "merged_changes_count": len(joint_changes)}

    result = evaluate(runner, task["app"], evaluation_state, check, reply)
    if joint_changes is not None and contract.item_type == "insert":
        result = with_joint_contacts_audit(runner, result, evaluation_state, check.params, joint_changes)
    addition = contract.expect.get("addition")
    if addition:
        result = evaluate_with_addition(runner, task["app"], state, base_check, addition,
                                        tables.rules["additions"], task_id, reply)
    recorder = None
    if task["app"] in office.OFFICE_APPS or check.answer is not None:
        recorder = RecordingReviewer(reviewer if reviewer is not None else NoReviewer())
        result = mark_pending(review_reports(
            result, card_expect=contract.card_expect, opening=card.get("opening", []), task=task, check=check,
            events=projected, state=state, reviewer=recorder,
            prerequisite_commits=tables.oral_reports.get(task_id, {}).get("prerequisite_commits", ()),
            rubric=tables.report_rubric, facts=tables.reference_facts.get(task_id)))

    own_checks = tables.rules["item_checks"].get(card.item_id, {})
    if contract.expect.get("mode") == "checks":
        result = select_checks(runner, task["app"], evaluation_state, check, result, contract.expect,
                               known=own_checks.get("known", ()))
    if own_checks:
        result = amended(runner, task["app"], evaluation_state, result, own_checks["amend"], reply)

    other_result = None
    if contract.pair:
        if other_state.get("collect_ok") is not True:
            raise RuntimeError("the second task's state was not collected")
        other_result = evaluate(runner, other_task["app"], other_state, other_check, reply)
        if joint_changes is not None:
            joint_params = other_check.params
            if contract.item_type == "insert":
                joint_params = {**joint_params, **{k: check.params[k] for k in JOINT_AUDIT_OWN_PARAMETERS
                                                   if k in check.params}}
            other_result = with_joint_contacts_audit(runner, other_result, other_state, joint_params, joint_changes)
        state["pair"] = {"b": {"base_passed": other_result["passed"]}}
        if contract.item_type == "switch" and contract.expect.get("mode", "base") == "base":
            result = other_result
        else:
            result = outcome(result["checks"] + other_result["checks"])

    finals = _predicate_values(contract.expect.get("final", []), contract, state)
    apply_rules(finals, state, tables.predicate_rules.get(card.item_id, {}))
    kind = tables.rules["additions"]["kinds"].get(addition["kind"]) if addition else None
    if kind and kind.get("predicate") in finals:
        tail = state.get("office", {}).get("tail_text")
        finals[kind["predicate"]] = (text_equal(addition["text"], tail, rules=MACOS_RULES)
                                     if isinstance(tail, str) else None)
    forbidden = _predicate_values(contract.forbid, contract, state)
    verdict, passed = _verdict(result, finals, forbidden)
    return {"result_verdict": verdict, "goal_passed": passed, "evaluation": result, "b_evaluation": other_result,
            "final_predicates": finals, "forbidden_predicates": forbidden, "pair_scopes": pair_scopes,
            "judgments": recorder.records if recorder is not None else []}

