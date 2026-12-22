"""NSWorkspace launch notification guard, with startup sweep and heartbeat.

Launch only inside the guest GUI user's login session. Requires guest Python's
existing PyObjC AppKit/Foundation. Does not change accounts, images or MDM.
Detection invalidates immediately, irrespective of whether termination succeeds.
"""

import argparse
import hashlib
import json
from pathlib import Path
import signal
import os
import time
from datetime import datetime, timezone


def match_app(app, policy):
    def norm(value):
        return str(value or "").casefold()

    matches = []
    for field, group in [("bundle_id", "bundle_ids"), ("name", "app_names")]:
        if norm(app.get(field)) in {norm(x) for x in policy.get(group, [])}:
            matches.append(field)
    path = str(app.get("path") or "")
    # Exact components, never substring "Terminal report.txt".
    if norm(Path(path).name) in {norm(x) for x in policy.get("executable_names", [])}:
        matches.append("executable_name")
    names = {norm(x) + ".app" for x in policy.get("app_names", [])}
    if any(norm(part) in names for part in Path(path).parts):
        matches.append("app_path")
    return matches


def audit_rows(rows, run_id, now=None, max_age_s=3):
    if not rows or any(r.get("run_id") != run_id for r in rows):
        return {"ok": False, "guard_alive": False, "policy_violations": [], "error": "missing/wrong run log"}
    contiguous = [r.get("seq") for r in rows] == list(range(1, len(rows) + 1))
    beats = [r for r in rows if r["event"] in ("ready", "heartbeat")]
    alive = bool(beats) and (now is None or 0 <= now - beats[-1]["guest_monotonic_s"] <= max_age_s)
    errors = [r for r in rows if r["event"] == "guard_error"]
    panel_gaps = [r for r in rows if r["event"] == "panel_sample_unknown"]
    if rows[-1]["event"] == "stopped":
        errors.extend(panel_gaps)
    if any(b["guest_monotonic_s"] - a["guest_monotonic_s"] > max_age_s for a, b in zip(beats, beats[1:])):
        errors.append({"reason": "Historical heartbeat gap"})
    sealed_violations = []
    if rows[0].get("execution_required"):
        if not any(r["event"] == "execution_ready" for r in rows):
            errors.append({"reason": "Execution recorder not ready"})
        if rows[-1]["event"] == "stopped":
            from .execution import audit_guard_events

            sealed = audit_guard_events(rows)
            sealed_violations = sealed["policy_violations"]
            if not sealed["ok"]:
                errors.extend({"reason": e} for e in sealed["errors"])
                if not sealed["errors"]:
                    errors.append({"reason": "Execution log not sealed cleanly"})
    result = {
        "ok": contiguous and bool(beats) and rows[0]["event"] == "started" and not errors,
        "guard_alive": alive and rows[-1]["event"] != "stopped",
        "policy_violations": [r for r in rows if r["event"] == "policy_violation"] + sealed_violations,
        "errors": errors,
        "panel_gaps": len(panel_gaps),
        "last_seq": rows[-1]["seq"],
    }
    if any(r["event"] == "execution_started" and r.get("judging_mode") == "validation" for r in rows):
        result["app_self_exec"] = [r for r in rows if r["event"] == "app_self_exec"]
    return result


class Guard:
    def __init__(self, policy, emit, terminate):
        self.policy, self.emit, self.terminate = policy, emit, terminate
        self.seen = set()
        self.entry_seen = set()
        self.baseline = set()

    def observe(self, app):
        reasons = match_app(app, self.policy)
        identity = (app.get("pid"), app.get("launch_time"))
        if not reasons or identity in self.seen:
            return
        self.seen.add(identity)
        self.emit("policy_violation", category="denied_application", app=app, matches=reasons)
        try:
            accepted = self.terminate(app)
            self.emit("termination_requested", pid=app["pid"], accepted=bool(accepted))
        except Exception as exc:
            self.emit("guard_error", reason="terminate: " + str(exc))

    def observe_entries(self, apps, processes, panels):
        from .code_entry import panel_hits, process_hits
        for app in apps:
            if panels.get(app["pid"], []) is None:
                self.emit("panel_sample_unknown", pid=app["pid"])
                continue
            snapshot = panels.get(app["pid"], [])
            diagnostics = getattr(snapshot, "diagnostics", {})
            if diagnostics.get("missing_role_count_sample"):
                self.emit(
                    "panel_role_unavailable",
                    pid=app["pid"],
                    launch_time=app.get("launch_time"),
                    diagnostics=diagnostics,
                )
            complete = getattr(snapshot, "complete", True)
            recovered = getattr(snapshot, "retry_errors", [])
            if recovered and complete:
                self.emit(
                    "panel_sample_recovered",
                    pid=app["pid"],
                    launch_time=app.get("launch_time"),
                    retry_errors=recovered,
                )
            for hit in panel_hits(app, panels.get(app["pid"], []), self.policy):
                key = ("panel", app["pid"], app.get("launch_time"), json.dumps(hit, sort_keys=True))
                if key not in self.entry_seen:
                    self.entry_seen.add(key)
                    self.emit("policy_violation", category="code_entry_panel", app=app, evidence=hit)
            if not complete:
                self.emit(
                    "panel_sample_unknown",
                    pid=app["pid"],
                    reason=snapshot.error,
                    retry_errors=recovered,
                    diagnostics=getattr(snapshot, "diagnostics", {}),
                )
                if snapshot.fatal:
                    self.emit("guard_error", reason=snapshot.error, pid=app["pid"])
        for hit in process_hits(apps, processes, self.policy, self.baseline):
            key = ("process", hit["app"]["pid"], hit["process"]["pid"], hit["process"]["executable"])
            if key not in self.entry_seen:
                self.entry_seen.add(key)
                self.emit("policy_violation", category="gui_interpreter_descendant", **hit)


def main(argv):
    parser = argparse.ArgumentParser()
    parser.add_argument("--guest-live", action="store_true", required=True)

    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--service-pid", type=int, required=True)
    parser.add_argument("--validation-allow-missing-role", action="store_true")
    parser.add_argument("--judging-mode", choices=("strict", "validation"), default="strict")
    parser.add_argument("--validation-base-app")
    args = parser.parse_args(argv)
    # Imports are deliberately below the explicit live boundary.
    import AppKit
    import Foundation
    import objc
    from .code_entry import AXPanels, read_processes, gui_candidates, pin_baseline, PanelSampler
    from .scan import ScanWorker
    from .execution import Recorder, ExecutionAudit
    from importlib.resources import files

    policy_bytes = files(__package__).joinpath("deny.json").read_bytes()
    policy = json.loads(policy_bytes)
    stream = args.log.open("x", buffering=1)
    seq = 0

    def emit(event, **fields):
        nonlocal seq
        seq += 1
        stream.write(
            json.dumps(
                {
                    "seq": seq,
                    "event": event,
                    "run_id": args.run_id,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "guest_monotonic_s": time.monotonic(),
                    **fields,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        stream.flush()

    emit("started", execution_required=True, policy_sha256=hashlib.sha256(policy_bytes).hexdigest())
    workspace = AppKit.NSWorkspace.sharedWorkspace()
    pending = {}

    def describe(app):
        return {
            "bundle_id": str(app.bundleIdentifier() or ""),
            "name": str(app.localizedName() or ""),
            "path": str(app.executableURL().path() if app.executableURL() else ""),
            "pid": int(app.processIdentifier()),
            "launch_time": str(app.launchDate() or ""),
        }

    def terminate(info):
        app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(info["pid"])
        pending[info["pid"]] = (app, time.monotonic())
        return app.forceTerminate() if app else True

    guard = Guard(policy, emit, terminate)
    panels = (
        PanelSampler(AXPanels(validation_allow_missing_role=True))
        if args.validation_allow_missing_role
        else PanelSampler(AXPanels())
    )
    execution = None

    class Observer(Foundation.NSObject):
        @objc.typedSelector(b"v@:@")
        def launched_(self, notification):
            try:
                info = describe(notification.userInfo()[AppKit.NSWorkspaceApplicationKey])
                guard.observe(info)
                if execution is not None:
                    execution.register_gui(info)
                    emit("execution_gui", app=info)
            except Exception as exc:
                emit("guard_error", reason="notification: " + str(exc))

    observer = Observer.alloc().init()
    center = workspace.notificationCenter()
    center.addObserver_selector_name_object_(
        observer, "launched:", AppKit.NSWorkspaceDidLaunchApplicationNotification, None
    )
    stopping = False

    def stop(*unused):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    recorder = Recorder(judging_mode=args.judging_mode)

    def consume_execution(row):
        if args.judging_mode == "validation":
            from .execution import consume_validation_execution

            return consume_validation_execution(row, execution, emit)
        emit("execution_event", record=row)
        verdict = execution.feed(row)
        if verdict == "policy_violation":
            emit("policy_violation", category="gui_unapproved_exec", evidence=row)
        if execution.errors:
            raise RuntimeError("; ".join(execution.errors))

    try:
        recorder.start()
        for app in workspace.runningApplications():
            guard.observe(describe(app))
        initial_processes = read_processes()
        trusted = [p for p in initial_processes if p["pid"] in (os.getpid(), args.service_pid)]
        if len(trusted) != 2:
            raise RuntimeError("Cannot pin guard/service identities")
        initial_apps = gui_candidates(
            [describe(a) for a in workspace.runningApplications()], initial_processes, trusted
        )
        if args.judging_mode == "validation":
            from .execution import validation_execution_options

            options = validation_execution_options(args.validation_base_app, workspace)
            execution = ExecutionAudit(trusted, initial_apps, **options)
            emit(
                "execution_started",
                trusted=trusted,
                gui=initial_apps,
                judging_mode="validation",
                base_app_path=execution.base_app_path,
            )
        else:
            execution = ExecutionAudit(trusted, initial_apps)
            emit("execution_started", trusted=trusted, gui=initial_apps)
        probe = recorder.ready(consume_execution)
        emit("execution_ready", probe_pid=probe)
        guard.baseline = pin_baseline(initial_apps, initial_processes, policy)
        emit("process_baseline", trusted=trusted, exemptions=[list(x) for x in guard.baseline])

        def scan_entries(apps):
            processes = read_processes()
            apps = gui_candidates(apps, processes, trusted)
            snapshots = {
                a["pid"]: panels.read(a) for a in apps if a["bundle_id"] in policy.get("code_entry_apps", {})
            }
            return apps, processes, snapshots

        guard.observe_entries(*scan_entries(initial_apps))
        worker = ScanWorker()
        emit(
            "ready",
            sensors=["launch", "code_entry_panel", "gui_interpreter_descendant", "eslogger_exec"],
            scan_max_age_s=worker.max_age_s,
        )
        last = last_entries = time.monotonic()
        while not stopping:
            Foundation.NSRunLoop.currentRunLoop().runUntilDate_(
                Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.1)
            )
            now = time.monotonic()
            first_exec_error = None
            for record in recorder.drain():
                try:
                    consume_execution(record)
                except Exception as exc:
                    if first_exec_error is None:
                        first_exec_error = exc
            if first_exec_error is not None:
                raise first_exec_error
            if recorder.proc.poll() is not None:
                raise RuntimeError("Execution recorder exited during task")
            result = worker.poll()
            if result is not None:
                guard.observe_entries(*result)
                emit("scan_completed")
            if worker.future is None and now - last_entries >= 1:
                worker.submit(scan_entries, [describe(a) for a in workspace.runningApplications()])
                last_entries = now
            if now - last >= 0.5:
                # Sweep is recovery/heartbeat, not the primary launch detector.
                for app in workspace.runningApplications():
                    guard.observe(describe(app))
                for pid, (app, started) in list(pending.items()):
                    if app is None or app.isTerminated():
                        emit("terminated", pid=pid)
                        del pending[pid]
                    elif now - started > 2:
                        emit("guard_error", reason="App survived forceTerminate", pid=pid)
                        del pending[pid]
                emit("heartbeat")
                last = now
    except Exception as exc:
        if args.validation_allow_missing_role:
            emit(
                "guard_error",
                reason=str(exc),
                diagnostics=getattr(getattr(exc, "snapshot", None), "diagnostics", {}),
            )
        else:
            emit("guard_error", reason=str(exc))
        raise
    finally:
        emit("stopping")
        if "worker" in locals():
            try:
                worker.close()
                result = worker.poll()
                if result is not None:
                    guard.observe_entries(*result)
                    emit("scan_completed")
            except Exception as exc:
                emit("guard_error", reason="Final code-entry scan: " + str(exc))
        try:
            probe = recorder.close(consume_execution)
            emit("execution_stopped", clean=execution is not None and not execution.errors, probe_pid=probe)
        except Exception as exc:
            emit("guard_error", reason="Execution shutdown: " + str(exc))
            emit("execution_stopped", clean=False)
        center.removeObserver_(observer)
        emit("stopped")
        stream.close()
