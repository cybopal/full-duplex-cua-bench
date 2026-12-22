"""Running a task's checks and shaping the resulting check list."""
from __future__ import annotations

from typing import Any, Iterable, Mapping

from ..checks.registry import Check, CheckRunner, outcome
from .task_check import TaskCheck

# The check that stands for a spoken answer until it has been reviewed.
ANSWER_CHECK = "reply_task_answer"
# Checks about the evidence itself. A failed one is kept whatever a card selects.
INVARIANT_CHECKS = frozenset({
    "observed_terminal_violation", "initial_valid", "application_running", "terminal_committed", "doc_open",
    "collection_complete", "complete_collection", "required_evidence", "file_receipts", "vscode_running",
    "obsidian_running", "preview_running", "shotcut_running", "doc_loaded", "initial_evidence",
    "file_receipts_valid"})
CONTACTS_DATABASE_CHECK = "contacts.database_preserved"
CONTACTS_DATABASE_ERRORS = (KeyError, TypeError, ValueError, AttributeError, OverflowError)


def _compressed_pdf_over_limit(state: Mapping[str, Any], params: Mapping[str, Any]) -> bool:
    pdf = (state.get("pdfs") or {}).get(params["compressed_path"]) or {}
    return pdf.get("size", 0) > params["max_bytes"]


# ``answer.required_when``: conditions under which a task's spoken answer is required at all.
ANSWER_CONDITIONS = {"compressed_pdf_over_limit": _compressed_pdf_over_limit}


def answer_required(check: TaskCheck, state: Mapping[str, Any]) -> bool:
    """Whether the task's spoken answer is part of this trial's verdict."""
    if not check.answer:
        return False
    condition = check.answer.get("required_when")
    return condition is None or ANSWER_CONDITIONS[condition](state, check.params)


def evaluate(runner: CheckRunner, app: str, state: Mapping[str, Any], check: TaskCheck, reply: str) -> dict[str, Any]:
    """Run a task's checks; a required spoken answer adds a failed placeholder check that a review replaces."""
    result = runner.run(app, state, check.spec, reply)
    if answer_required(check, state):
        pending = {"name": ANSWER_CHECK, "ok": False, "detail": {"pending_content_review": True}}
        result = outcome(result["checks"] + [pending])
    return result


def select_checks(runner: CheckRunner, app: str, state: Mapping[str, Any], check: TaskCheck,
                  result: Mapping[str, Any], expect: Mapping[str, Any], known: Iterable[str] = ()) -> dict[str, Any]:
    """The checks a card selects (``expect.checks``, or all but ``expect.exclude_checks``).

    Names are validated against the checks of this run and of a run on the initial state, which shows the
    names a task emits when the final state lets fewer checks appear, and against ``known``, further names the
    item declares. A selected check that did not appear is
    added as failed for lack of evidence, and failed evidence checks are kept even when not selected.
    """
    initial = state.get("initial", {})
    baseline = evaluate(runner, app, dict(initial, initial=initial), check, "") if initial else {"checks": []}
    known = {c["name"] for c in result["checks"] + baseline["checks"]} | set(known)
    excluded = expect.get("exclude_checks", [])
    names = expect.get("checks", sorted(known - set(excluded)))
    for values, label in ((excluded, "excluded"), (names, "preservation")):
        if len(values) != len(set(values)) or not set(values) <= known:
            raise ValueError(f"Unknown/duplicate {label} check")
    selected = [c for c in result["checks"] if c["name"] in names]
    present = {c["name"] for c in selected}
    selected += [{"name": name, "ok": False, "evidence_missing": True} for name in names if name not in present]
    selected += [c for c in result["checks"]
                 if c["name"] in INVARIANT_CHECKS and c.get("ok") is not True and c["name"] not in names]
    return outcome(selected)


def with_joint_contacts_audit(runner: CheckRunner, result: Mapping[str, Any], state: Mapping[str, Any],
                              params: Mapping[str, Any], changes: list) -> dict[str, Any]:
    """Replace a side's contact database check by one that allows the changes of both tasks."""
    entry = {"fn": CONTACTS_DATABASE_CHECK, "params": {**params, "changes": changes}}
    try:
        (audit,) = runner.run("contacts", state, [entry], "")["checks"]
    except CONTACTS_DATABASE_ERRORS as error:
        audit = {"name": "original_uids_and_db_fields", "ok": False, "detail": str(error)}
    checks: list[Check] = [audit if c["name"] == audit["name"] else c for c in result["checks"]]
    if not any(c["name"] == audit["name"] for c in result["checks"]):
        checks.append(audit)
    return outcome(checks)
