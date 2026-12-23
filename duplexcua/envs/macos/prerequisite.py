"""Evaluate opt-in trigger prerequisites on the host. Never send target values to the guest."""
from __future__ import annotations


def reader_rule(card, base):
    events = [ev for ev in card["events"] if ev["trigger"].get("require_prerequisite")]
    if not events:
        return None
    event, = events
    if card["type"] != "switch" or event.get("state_trigger", {}).get("before_commit") != "c2":
        raise ValueError("unsupported prerequisite trigger")
    if card["app"] == "finder":
        checks = base["check"]
        target, = [c["params"] for c in checks if c["fn"] == "finder.entry_flag" and c["params"]["key"] == "locked"]
        source, = [c["params"] for c in checks if c["fn"] == "finder.entry" and c["params"]["path"] == target["path"]]
        return event["event_id"], "copy", (target["path"], source["sha256"])
    if card["app"] == "clock":
        changes, = [c["params"]["changes"] for c in base["check"] if c["fn"] == "records.after_changes"]
        first, second = changes
        if first["collection"] == second["collection"] == "cities":
            return event["event_id"], "cities", (first["add"], second["add"])
    raise ValueError("unsupported prerequisite reader")


def _fingerprints(files):
    return {path: (entry["type"], entry.get("sha256"), entry.get("target")) for path, entry in files.items()}


def ready(rule, initial, current):
    """True only when the first change is present and the second has not happened."""
    _, kind, (first, second) = rule
    if kind == "copy":
        file = current["files"].get(first)
        return bool(file and file["type"] == "file" and file.get("sha256") == second and file.get("locked") is False)
    if kind == "cities":
        before = initial["batch4"]
        return (before["complete"] is True and first not in before["cities"] and second not in before["cities"]
                and sorted(current["cities"]) == sorted(before["cities"] + [first])
                and _fingerprints(current["files"]) == _fingerprints(before["files"]))
    raise ValueError("unknown prerequisite")
