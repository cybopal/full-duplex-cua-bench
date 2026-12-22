"""The guard record of a macOS trial and what it does to the outcome.

During a trial a guard inside the controlled machine watches for programs the agent is not
allowed to start. The runner stores its findings in ``meta.json``:

  guard_policy_violations   what the guard saw (``denied_application``, ``gui_unapproved_exec``)
  guard_violation_causes    the processes involved, for diagnosis
  guard_incomplete, guard_incomplete_since, guard_audit
                            the guard did not cover the whole trial
  app_self_exec             an application re-executing its own program (noted, not a violation)

A guard hit counts against the agent only when the agent itself asked for that application:
an ``activate_app`` call for the same bundle, with the hit inside the execution of that
call. Then the trial is a valid failure (``policy_violation``). A hit that cannot be
attributed makes the trial invalid (``policy_invalid``), because the application state can
no longer be trusted. A trial that already failed for infrastructure reasons stays that way.
"""
from __future__ import annotations

import copy
from typing import Any, Mapping, Sequence

from ...api import Event
from ..evidence.macos_rows import staged

GUARD_FIELDS = ("app_self_exec", "guard_policy_violations", "guard_violation_causes", "guard_incomplete",
                "guard_incomplete_since", "guard_audit")
APP_EXECUTABLE_MARK = ".app/Contents/MacOS/"
ACTIVATE_TOOL = "activate_app"
# A hit is attributed to an activation only within this time after the call started inside the machine.
ATTRIBUTION_WINDOW_S = 10
INFRA_ERROR, POLICY_VIOLATION, POLICY_INVALID = "infra_error", "policy_violation", "policy_invalid"


def guard_gap(record: Any) -> bool:
    """Whether a guard record (or anything nested in it) says the guard missed part of the trial."""
    if isinstance(record, Mapping):
        if record.get("guard_incomplete") or record.get("guard_incomplete_since"):
            return True
        audit = record.get("guard_audit")
        if isinstance(audit, Mapping) and (audit.get("ok") is False or audit.get("errors")):
            return True
        return any(guard_gap(item) for item in record.values() if isinstance(item, (Mapping, list)))
    if isinstance(record, list):
        return any(guard_gap(item) for item in record)
    return False


def guard_record(meta: Mapping[str, Any]) -> dict[str, Any]:
    """The guard fields of a trial's metadata."""
    return {key: meta[key] for key in GUARD_FIELDS if key in meta}


def _number(value: Any) -> bool:
    return isinstance(value, (int, float))


def _hit_target(hit: Any) -> tuple[Any, Any]:
    """``(executable path, bundle id)`` of the program a guard hit is about."""
    if not isinstance(hit, Mapping):
        return None, None
    if hit.get("category") == "denied_application":
        app = hit.get("app") or {}
        return (app.get("path"), app.get("bundle_id")) if isinstance(app, Mapping) else (None, None)
    if hit.get("category") == "gui_unapproved_exec":
        evidence = hit.get("evidence") or {}
        target = (evidence.get("target") or {}) if isinstance(evidence, Mapping) else {}
        return (target.get("path"), target.get("signing_id")) if isinstance(target, Mapping) else (None, None)
    return None, None


def launched_by_agent(violations: Sequence[Any], events: Sequence[Event]) -> bool:
    """Whether some guard hit is an application the agent explicitly activated.

    The agent's ``activate_app`` request must name the bundle the guard saw, and the hit must
    fall inside the execution of that call on the machine's own clock. A click or an opened
    file near the hit is not evidence of ownership.
    """
    issued = {e["call_id"] for e in staged(events, "tool_call", "issued")
              if e.get("issued_as") == "action" and e.get("call_id")}
    requested = {e["call_id"]: e["arguments"].get("bundle_id") for e in staged(events, "tool_call", "requested")
                 if e.get("name") == ACTIVATE_TOOL and e.get("call_id") in issued
                 and isinstance(e.get("arguments"), Mapping)}
    started = [e for e in staged(events, "tool_call", "guest") if e.get("name") == ACTIVATE_TOOL
               and e.get("call_id") in requested and _number(e.get("guest_monotonic_s"))]
    ended = {e["call_id"]: e["guest_monotonic_s"] for e in staged(events, "tool_return", "guest")
             if e.get("name") == ACTIVATE_TOOL and e.get("call_id") in requested
             and _number(e.get("guest_monotonic_s"))}
    for hit in violations:
        path, bundle_id = _hit_target(hit)
        moment = hit.get("guest_monotonic_s") if isinstance(hit, Mapping) else None
        if (not isinstance(path, str) or APP_EXECUTABLE_MARK not in path or not isinstance(bundle_id, str)
                or not bundle_id or not _number(moment)):
            continue
        for start in started:
            call_id = start["call_id"]
            if requested[call_id] != bundle_id:
                continue
            elapsed = moment - start["guest_monotonic_s"]
            if 0 <= elapsed <= ATTRIBUTION_WINDOW_S and call_id in ended and moment <= ended[call_id]:
                return True
    return False


def agent_violation(meta: Mapping[str, Any], events: Sequence[Event], failure_kind: Any) -> bool:
    """Whether the guard record proves a policy violation of the agent.

    Requires a complete guard record and a trial that did not fail for infrastructure reasons:
    the runner turns a failed final guard check or cleanup audit into an infrastructure failure.
    """
    violations = meta.get("guard_policy_violations")
    return bool(violations) and failure_kind != INFRA_ERROR and not guard_gap(guard_record(meta)) \
        and launched_by_agent(violations, events)


def apply_guard(outcome: dict[str, Any], meta: Mapping[str, Any], events: Sequence[Event]) -> None:
    """Copy the guard record into the outcome and apply its consequences to the verdicts."""
    if meta.get("app_self_exec"):
        outcome["app_self_exec"] = copy.deepcopy(meta["app_self_exec"])
    violations = meta.get("guard_policy_violations")
    if violations:
        outcome["guard_policy_violations"] = copy.deepcopy(violations)
        outcome["guard_violation_causes"] = copy.deepcopy(meta.get("guard_violation_causes") or [])
        if outcome["failure_kind"] != INFRA_ERROR:
            if agent_violation(meta, events, outcome["failure_kind"]):
                outcome.update(valid=True, result_verdict="fail", failure_kind=POLICY_VIOLATION)
                if outcome["process_verdict"] not in ("pass", "fail"):
                    outcome["process_verdict"] = "not_applicable"
            else:
                outcome.update(valid=False, failure_kind=POLICY_INVALID)
    if meta.get("guard_incomplete") and meta.get("guard_incomplete_since") is not None:
        outcome["guard_incomplete"] = True
        outcome["guard_incomplete_since"] = meta["guard_incomplete_since"]
