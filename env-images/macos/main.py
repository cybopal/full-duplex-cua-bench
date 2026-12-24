"""One service instance per clone. Only the authenticated SSH channel carries requests."""
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import platform
import sys
import threading
import time

from guest.catalog import TOOLS
from guest.desktop import Desktop
from guest.mac_backend import MacBackend
from guest.native import AX_VERSION
from guest import collect, setup
from guest.guard import prepare
from guest.guard.audit import Audit, capabilities

API = "1.0"
LIMIT = 16 * 1024**2
MAX_STATE_BYTES = 256 * 1024**2


def send_reply(stream, seq, reply):
    raw = json.dumps(dict(api=API, seq=seq, **reply), ensure_ascii=False).encode()
    if len(raw) > MAX_STATE_BYTES:
        raise ValueError("oversized guest state")
    if len(raw) + 1 > LIMIT:
        header = dict(api=API, seq=seq, bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        stream.write(json.dumps(header).encode() + b"\n")
    stream.write(raw)
    stream.write(b"\n")
    stream.flush()


class Service:
    def __init__(self):
        self.desktop = None
        self.events = []
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread = None
        self.sealed = False
        self.prepared = None
        self.audit_closed = False
        self.audit = None

    def log(self, event, **fields):
        with self.lock:
            self.events.append(dict(event=event, guest_monotonic_s=time.monotonic(), **fields))

    def monitor(self):
        import objc
        while not self.stop.wait(.1):
            with objc.autorelease_pool():
                self.desktop.monitor_once()

    def close(self):
        self.stop.set()
        if self.thread:
            self.thread.join(5)
            if self.thread.is_alive():
                raise RuntimeError("monitor failed to stop")
        self.sealed = True

    def handle(self, method, params):
        if method == "hello":
            return dict(api=API, service_digest=hashlib.sha256(Path(sys.argv[0]).read_bytes()).hexdigest(),
                        ax_version=AX_VERSION, observation_format="ax4/2", tools=TOOLS, allow_commands=False,
                        guest=dict(os=platform.mac_ver()[0], python=platform.python_version(), **capabilities()))
        if method == "clock":
            return {"guest_monotonic_s": time.monotonic()}
        if method == "session.open" and self.desktop is None and not self.sealed:
            if params.get("profile") != "ax" or params.get("allow_commands") is not False:
                raise ValueError("expected AX without commands")
            backend = MacBackend()
            backend.release_modifiers()
            self.desktop = Desktop(backend, params["deny"], self)
            self.thread = threading.Thread(target=self.monitor, daemon=True)
            self.thread.start()
            return {"ok": True}
        if self.desktop is None:
            raise ValueError("session required")
        if method == "audit.check" and not self.sealed and self.prepared is None and not self.audit:
            from guest.guard.selftest import selftest

            if Path(sys.argv[0]).resolve() != Path("/opt/duplexcua/service.pyz"):
                raise RuntimeError("the live check requires an installed guest")
            prepare.guest_prepare()
            prepare.accessibility()
            self.audit = Audit()
            try:
                live = self.audit.start(None, None)
                if live.get("guard_incomplete") or live["policy_violations"]:
                    raise RuntimeError("guard not ready for the launch check")
                result = selftest(self.audit)
            finally:
                self.close()
                status = self.audit.seal()
            if status.get("guard_incomplete") or not status["policy_violations"]:
                raise RuntimeError("guard check did not produce complete evidence")
            return result
        if method == "setup" and not self.sealed and self.prepared is None:
            tasks = params["tasks"]
            if len(tasks) not in (1, 2):
                raise ValueError("unsupported setup composition")
            prepare.guest_prepare()
            if len(tasks) == 1:
                setup.prepare(tasks[0])
            else:
                from guest.paired import phases
                for phase in phases(*tasks):
                    setup.prepare(phase)
            self.prepared = tasks
            return {"ok": True}
        if method == "audit.start" and self.prepared and not self.sealed and self.audit is None:
            prepare.guest_prepare()
            flags = prepare.accessibility()
            prepare.guest_prepare()
            self.audit = Audit()
            status = self.audit.start(self.prepared[0]["app"], params.get("reference"))
            return dict(status, accessibility_flags=flags)
        if method == "seal" and self.sealed and self.audit:
            status = self.audit.seal()
            self.audit_closed = True
            return dict(status, violations=self.desktop.violations)
        if method == "collect" and self.prepared:
            phase = params["phase"]
            if not ((phase == "initial" and not self.sealed) or (phase == "final" and self.audit_closed)):
                raise ValueError("invalid collection phase")
            task = self.prepared[params["task"]]
            app = task["app"]
            office_task = app in ("writer", "calc")
            actions = None
            if office_task and phase == "final" and params["task"] == 0:
                from guest.office_ui import dismiss

                actions = dismiss()
            state = collect.state(app, task["collect"])
            if actions is not None:
                state["office_cleanup"] = actions
            if state.get("outside_save") and phase == "initial":
                raise ValueError("unexpected Office document at setup")
            if office_task and params.get("preserve") and state["collect_ok"] and not state.get("outside_save"):
                from guest.office import preserve

                preserve(app, state)
            return state
        if method == "collect.extra" and self.prepared and self.audit_closed:
            return collect.state(self.prepared[0]["app"], params["config"])
        if method == "sample" and self.prepared and self.audit and not self.sealed:
            from guest.passive import sample
            try:
                return {"ok": True, "complete": True, "state": sample(self.prepared[0])}
            except (ValueError, OSError, TypeError, RuntimeError):
                return {"ok": False, "complete": False}
        if method == "events":
            with self.lock:
                return {"events": self.events[params.get("offset", 0):]}
        if method == "health":
            status = self.audit.report() if self.audit else {}
            status["ok"] = self.desktop.monitor_failures < 10 and status.get("ok", True)
            return dict(status, violations=list(self.desktop.violations))
        if method == "quiesce":
            self.close()
            return {"ok": True}
        if method == "tool.call" and not self.sealed and (not self.prepared or self.audit):
            ident, name = params["call_id"], params["name"]
            self.log("operation_start", call_id=ident, tool=name)
            result = self.desktop.call(name, params["arguments"])
            self.log("operation_end", call_id=ident, tool=name, ok=result.get("ok", False))
            return result
        raise ValueError("unsupported method or session state")


def serve():
    service = Service()
    try:
        while line := sys.stdin.buffer.readline(LIMIT + 1):
            if len(line) > LIMIT or not line.endswith(b"\n"):
                return
            request = json.loads(line)
            try:
                if request["api"] != API:
                    raise ValueError("version mismatch")
                pool = nullcontext()
                if request["method"] == "session.open" or service.desktop:
                    import objc
                    pool = objc.autorelease_pool()
                with pool:
                    result = service.handle(request["method"], request["params"])
                reply = {"result": result}
            except Exception as error:
                reply = {"error": type(error).__name__}
            send_reply(sys.stdout.buffer, request["seq"], reply)
    finally:
        try:
            service.close()
        finally:
            if service.audit:
                service.audit.close()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--collect"]:
        collect.worker(sys.argv[2])
    elif sys.argv[1:2] == ["--guard"]:
        from guest.guard.watch import main
        main(sys.argv[2:])
    elif sys.argv[1:2] == ["--worker"]:
        setup.worker()
    else:
        serve()
