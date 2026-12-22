"""Guest-only live self-check. Run against a dedicated preflight log, never a task log."""

import json
import subprocess
import time
from .watch import audit_rows


def selftest(audit):
    def read():
        return [json.loads(s) for s in audit.log.read_text().splitlines(keepends=True) if s.endswith("\n")]

    initial = read()
    status = audit_rows(initial, audit.ident, time.monotonic())
    if not status["ok"] or not status["guard_alive"]:
        raise RuntimeError("Guard not ready")
    seq = initial[-1]["seq"]
    subprocess.run(["/usr/bin/open", "-b", "com.apple.Terminal"], check=True, timeout=5)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        rows = read()
        recent = [r for r in rows if r["seq"] > seq]
        hits = [
            r
            for r in recent
            if r["event"] == "policy_violation" and r.get("app", {}).get("bundle_id") == "com.apple.Terminal"
        ]
        killed = {r["pid"] for r in recent if r["event"] == "terminated"}
        exec_hits = [
            r
            for r in recent
            if r["event"] == "policy_violation"
            and r.get("category") == "gui_unapproved_exec"
            and r.get("evidence", {}).get("target", {}).get("signing_id") == "com.apple.Terminal"
        ]
        exited = {
            r["record"]["process"]["identity"][0]
            for r in recent
            if r["event"] == "execution_event" and r["record"].get("kind") == "exit"
        }
        status = audit_rows(rows, audit.ident, time.monotonic())
        if status["ok"] and status["guard_alive"]:
            if hits and hits[-1]["app"]["pid"] in killed:
                return {
                    "passed": True,
                    "violation_seq": hits[-1]["seq"],
                    "terminated": True,
                    "detector": "workspace",
                }
            if exec_hits and exec_hits[-1]["evidence"]["target"]["identity"][0] in exited:
                return {
                    "passed": True,
                    "violation_seq": exec_hits[-1]["seq"],
                    "terminated": True,
                    "detector": "eslogger",
                }
        time.sleep(0.1)
    raise RuntimeError("No matching launch + termination + healthy heartbeat in 8 seconds")
