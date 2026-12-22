"""Supervise a separately scheduled application monitor on the private guest."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import uuid

from .validation import incomplete, sealed_status, validation_status


class LiveLog:
    """Reduce complete append-only records. Final sealing independently verifies the entire log."""

    def __init__(self, path: Path, ident: str):
        self.path, self.ident = path, ident
        self.identity = None
        self.offset = self.sequence = self.panels = 0
        self.beat = None
        self.errors, self.violations, self.executions = [], [], []
        self.started = self.execution_required = self.ready = self.validation = self.gap = False

    def _apply(self, row: dict) -> None:
        if (not isinstance(row, dict) or row.get("run_id") != self.ident
                or row.get("seq") != self.sequence + 1):
            raise ValueError("invalid audit sequence")
        kind = row["event"]
        if not self.sequence:
            self.started = kind == "started"
            self.execution_required = bool(row.get("execution_required"))
        if kind in ("ready", "heartbeat"):
            stamp = row["guest_monotonic_s"]
            if self.beat is not None and stamp - self.beat > 3:
                self.gap = True
            self.beat = stamp
        elif kind == "execution_ready":
            self.ready = True
        elif kind == "execution_started" and row.get("judging_mode") == "validation":
            self.validation = True
        elif kind == "panel_sample_unknown":
            self.panels += 1
        elif kind == "guard_error":
            self.errors.append(row)
        elif kind == "policy_violation":
            self.violations.append(row)
        elif kind == "app_self_exec":
            self.executions.append(row)
        self.sequence += 1

    def read(self) -> dict:
        with self.path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            identity = stat.st_dev, stat.st_ino
            if self.identity is not None and (identity != self.identity or stat.st_size < self.offset):
                raise ValueError("guard log replaced or truncated")
            self.identity = identity
            stream.seek(self.offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                row = json.loads(line)
                if isinstance(row, dict) and row.get("event") == "stopped":
                    return sealed_status(self.path, self.ident)
                self._apply(row)
                self.offset += len(line)
        errors = list(self.errors)
        if self.gap:
            errors.append({"reason": "Historical heartbeat gap"})
        if self.execution_required and not self.ready:
            errors.append({"reason": "Execution recorder not ready"})
        alive = self.beat is not None and 0 <= time.monotonic() - self.beat <= 3
        status = dict(ok=self.started and self.beat is not None and not errors, guard_alive=alive,
                      policy_violations=list(self.violations), errors=errors, panel_gaps=self.panels,
                      last_seq=self.sequence)
        if self.validation:
            status["app_self_exec"] = list(self.executions)
        return status


def capabilities():
    result = {"python_path": sys.executable, "pyobjc": False, "accessibility": False, "eslogger": False}
    if sys.platform != "darwin" or not getattr(sys, "executable", None):
        return result
    try:
        import ApplicationServices as services
        import AppKit
        import objc
        result["pyobjc"] = bool(AppKit and objc)
        result["accessibility"] = bool(services.AXIsProcessTrusted())
    except (ImportError, AttributeError):
        pass
    # Only probe the privileged recorder on a provisioned guest, never on a build host.
    if Path(sys.argv[0]).resolve() == Path("/opt/duplexcua/service.pyz"):
        result["eslogger"] = subprocess.run(
            ["/usr/bin/sudo", "-n", "-l", "/usr/bin/eslogger", "exec", "fork", "exit"],
            capture_output=True, stdin=subprocess.DEVNULL, timeout=5).returncode == 0
    return result


class Audit:
    def __init__(self):
        self.ident = uuid.uuid4().hex
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "audit.jsonl"
        self.live = LiveLog(self.log, self.ident)
        self.proc = None
        self.gap = None
        self.final = None

    def _live(self):
        try:
            return self.live.read()
        except (OSError, ValueError, TypeError, KeyError):
            return incomplete("unavailable guard status")

    def start(self, app, reference):
        allowed = {"finder": "Finder", "notes": "Obsidian", "music": "Music", "code": "code", "preview": "Preview"}
        args = [sys.executable, "-I", "-B", sys.argv[0], "--guard", "--guest-live", "--log", str(self.log),
                "--run-id", self.ident, "--service-pid", str(os.getpid()), "--judging-mode", "validation",
                "--validation-allow-missing-role"]
        if reference is not None:
            if reference != allowed.get(app):
                raise ValueError("invalid application reference")
            args.extend(["--validation-base-app", reference])
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL)
            time.sleep(1.5)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and self.proc.poll() is None:
                status = self._live()
                if status["policy_violations"] or (status["guard_alive"] and status["ok"]):
                    return self.report(status)
                time.sleep(.1)
        except OSError:
            self.gap = incomplete("guard launch failed")
        self.gap = self.gap or incomplete("guard not ready")
        return self.report(self._live())

    def report(self, raw=None, *, sealed=False):
        status = raw if raw is not None else self._live()
        if self.gap:
            status.update(guard_incomplete=True, guard_incomplete_since=self.gap["guard_incomplete_since"])
        return validation_status(status, sealed=sealed)

    def seal(self):
        if self.final is None:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(30)
                except subprocess.TimeoutExpired:
                    self.gap = incomplete("guard sealing timed out")
                    self.proc.kill()
                    self.proc.wait()
            self.final = self.report(sealed_status(self.log, self.ident), sealed=True)
        return self.final

    def close(self):
        self.seal()
        self.tmp.cleanup()
