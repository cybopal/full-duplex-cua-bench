"""Validation-only guard evidence adapter; no changes to strict audit_rows.

The lifecycle still requires a working guest service and final collector. Only
guard completeness is downgraded to unchecked; positive evidence is retained.
"""

import copy
import json
from datetime import datetime, timezone


def incomplete(reason):
    return {
        "ok": False,
        "guard_alive": False,
        "policy_violations": [],
        "error": reason,
        "guard_incomplete_since": datetime.now(timezone.utc).isoformat(),
    }


def sealed_status(path, run_id):
    """Keep positive evidence in a crashed/truncated guard log."""
    from .watch import audit_rows

    rows, errors = [], []
    try:
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("non-object row")
                rows.append(row)
            except ValueError:
                errors.append("Unreadable guard row")
    except OSError:
        errors.append("Sealed guard log unavailable")
    try:
        result = audit_rows(rows, run_id)
        result["ok"] = result["ok"] and bool(rows) and rows[-1].get("event") == "stopped"
    except (KeyError, TypeError, ValueError):
        result = incomplete("Sealed guard audit unreadable")
    # Even a malformed envelope cannot erase an observed violation in this run.
    hits = [r for r in rows if r.get("run_id") == run_id and r.get("event") == "policy_violation"]
    for hit in hits:
        if hit not in result.setdefault("policy_violations", []):
            result["policy_violations"].append(hit)
    if errors:
        result["ok"] = False
        result.setdefault("errors", []).extend({"reason": error} for error in errors)
    notes = [r for r in rows if r.get("run_id") == run_id and r.get("event") == "app_self_exec"]
    if notes:
        result["app_self_exec"] = notes
    result["guard_violation_causes"] = violation_causes(result.get("policy_violations", []), rows)
    return result


def validation_status(status, *, sealed=False):
    result = copy.deepcopy(status)
    missing = (
        result.get("guard_incomplete")
        or not result.get("ok")
        or (not sealed and not result.get("guard_alive"))
    )
    if not missing:
        return result
    raw = result.get("guard_audit", copy.deepcopy(status))
    result["guard_audit"] = raw
    result["guard_incomplete"] = True
    times = [r["timestamp"] for r in raw.get("errors", []) if isinstance(r, dict) and r.get("timestamp")]
    result["guard_incomplete_since"] = result.get("guard_incomplete_since") or (
        min(times) if times else datetime.now(timezone.utc).isoformat()
    )
    # These are lifecycle readiness fields, not a clean guard certification.
    # The original values stay in guard_audit; service failures remain failures.
    result["ok"] = result.get("service_ok", True) is True
    if not sealed:
        result["guard_alive"] = True
    return result


def violation_causes(violations, events=()):
    """Diagnostic paths only; never infer an exemption from parentage."""
    nodes = {}
    for event in events:
        record = event.get("record", event.get("evidence", event))
        for key in ("process", "target", "child"):
            node = record.get(key, {})
            if node.get("identity") and node.get("path"):
                nodes[tuple(node["identity"])] = node["path"]
    causes = []
    for hit in violations:
        record = hit.get("evidence", hit)
        target = record.get("target", {})
        source = record.get("process", {})
        app = hit.get("app", {})
        parent = None
        if target:
            parent = nodes.get(tuple(target.get("parent", ())))
            if parent is None and target.get("parent") and target.get("parent") == source.get("identity"):
                parent = source.get("path")
            process_path = target.get("path")
        else:
            process_path = (
                source.get("executable") or source.get("path") or app.get("executable") or app.get("path")
            )
            if source.get("ppid") is not None and source.get("ppid") == app.get("pid"):
                parent = app.get("executable") or app.get("path")
        row = {
            "category": hit.get(
                "category", "gui_unapproved_exec" if record.get("kind") == "exec" else "unknown"
            ),
            "process_path": process_path,
            "parent_process_path": parent,
        }
        if row not in causes:
            causes.append(row)
    return causes
