#!/usr/bin/env python3
"""In-process inspection operations with no command or screenshot interface."""

import os
from pathlib import Path
import threading
import time
from contextlib import nullcontext
import uuid

from .common import Timeline
from .interface import validate, POINTER_NAMES
from .screen import screen_geometry, to_native
from .ax_core import AXError, AppPolicy
from .ax1_core import AX1Controller
from .action_gate import ActionGate
from .interface import AX1_BY_NAME


class Service:
    def __init__(self, backend, log):
        self.track = "ax"
        self.tool_names = set(AX1_BY_NAME)
        self.policy = AppPolicy()
        self.ax = AX1Controller(backend, self.policy, include_geometry=False)
        self.backend, self.log = backend, Timeline(log)
        self.violations = []
        self.stopping = False
        self.monitor_failures = 0
        self.last_monitor_log = 0
        self.last_inventory = None
        self.seen_violations = set()
        self.guard_lock = threading.RLock()
        self.gate = ActionGate()
        self.events = []
        self.events_lock = threading.Lock()

    def record_event(self, event, **data):
        row = {"event": event, "guest_monotonic_s": time.monotonic(), **data}
        with self.events_lock:
            self.events.append(row)
        self.log.log(event, **{k: v for k, v in row.items() if k != "event"})

    def guard(self):
        # Fresh per-pass app objects; no shared NSWorkspace/cache access in monitor.
        with self.guard_lock:
            found = self.backend.enforce_policy(self.policy)
            inventory = getattr(self.backend, "last_inventory", None)
            if inventory != self.last_inventory or time.monotonic() - self.last_monitor_log >= 5:
                self.log.log("application_monitor", applications=inventory, detected=len(found))
                self.last_inventory = inventory
                self.last_monitor_log = time.monotonic()
            for violation in found:
                key = (violation.get("pid"), violation.get("bundle_id"))
                if key in self.seen_violations:
                    continue
                self.seen_violations.add(key)
                self.violations.append(violation)
                self.log.log("policy_violation", **violation)
            return found

    def monitor_once(self):
        try:
            self.guard()
            if self.monitor_failures:
                self.log.log("guard_recovered", attempts=self.monitor_failures)
            self.monitor_failures = 0
        except Exception as exc:
            self.monitor_failures += 1
            if self.monitor_failures == 1:
                self.log.log("guard_retry", error=str(exc))
            elif self.monitor_failures == 10:
                self.log.log("guard_error", error=str(exc), consecutive_failures=10)

    def call(self, name, args, call_id=None):
        call_id = call_id or uuid.uuid4().hex
        quiet = name in ("_events", "_clock", "_health")
        if not quiet:
            self.log.log("call_start", call_id=call_id, tool=name, arguments=args)
        mutations = {
            "observe",
            "element_action",
            "type_text",
            "press_key",
            "activate_app",
            "open_file",
        } | POINTER_NAMES
        if self.track == "ax":
            mutations |= {
                "scroll_element",
                "select_many",
                "select_text_range",
                "drag_drop",
                "read_element_text",
                "read_selection",
            }
        operation_started = False
        try:
            with self.gate.operation() if name in mutations else nullcontext():
                if name in mutations:
                    operation_started = True
                    self.record_event("operation_start", call_id=call_id, tool=name)
                    if self.stopping:
                        raise RuntimeError("Service is quiescing")
                result = self._call(name, args, call_id)
        except Exception as exc:
            result = {
                "ok": False,
                "error": {"code": getattr(exc, "code", "REQUEST_FAILED"), "message": str(exc)},
            }
        if operation_started:
            self.record_event("operation_end", call_id=call_id, tool=name, ok=result.get("ok", False))
        if not quiet:
            self.log.log("call_end", call_id=call_id, tool=name, result=result)
        return result

    def _call(self, name, args, call_id):
        try:
            if name not in self.tool_names:
                raise ValueError("Tool unavailable in observation profile: " + self.track)
            validate(name, args, self.track)
            if name == "say":
                raise ValueError("say belongs to host")
            with self.ax.lock:
                self.guard()
                if name == "observe":
                    result = self.ax.observe(**args)
                elif name in POINTER_NAMES:
                    self.policy.check(self.backend.frontmost()["bundle_id"])
                    screen = screen_geometry(self.backend.screen_info())
                    point = to_native(screen, args["screen_id"], args["x"], args["y"])
                    options = {}
                    if name == "drag":
                        options.update(
                            to_point=to_native(screen, args["screen_id"], args["to_x"], args["to_y"]),
                            duration_s=args.get("duration_s", 0.4),
                        )
                    if name == "scroll":
                        options.update(dx=args.get("dx", 0), dy=args["dy"])
                    self.ax.invalidate()
                    self.backend.pointer(name, point, **options)
                    result = {"ok": True, "screen": screen, "observation_invalidated": True}
                elif name == "read_element_text":
                    result = self.ax.read_text(**args)
                elif name == "read_selection":
                    result = self.ax.read_selection(**args)
                elif name in ("scroll_element", "select_many", "select_text_range", "drag_drop"):
                    result = self.ax.semantic(name, **args)
                elif name == "element_action":
                    result = self.ax.action(**args)
                else:
                    self.ax.invalidate()
                    if name == "activate_app":
                        self.policy.check(args["bundle_id"])
                        bundle = self.backend.resolve_app(args["bundle_id"])
                        self.policy.check(bundle)
                        if self.track == "ax":
                            self.ax.expected_bundle_id = bundle
                        ok = self.backend.activate(bundle)
                    elif name == "open_file":
                        raw = args["path"]
                        if not os.path.isabs(raw) or not os.path.exists(raw):
                            raise ValueError("Existing absolute guest file path required")
                        path = os.path.realpath(raw)
                        # .app is an application, not a document. Executable scripts can launch terminals.
                        if (
                            any(part.lower().endswith(".app") for part in Path(path).parts)
                            or path.lower().endswith(
                                (".command", ".terminal", ".itermcolors", ".scpt", ".workflow", ".sh")
                            )
                            or os.path.isfile(path)
                            and os.access(path, os.X_OK)
                        ):
                            raise AXError(
                                "APP_DENIED",
                                "Application bundles, executable files and launch scripts cannot be opened",
                            )
                        bundle = self.backend.default_app(path)
                        self.policy.check(bundle)
                        if self.track == "ax":
                            self.ax.expected_bundle_id = bundle
                        ok = self.backend.open_file(path, bundle)
                    else:
                        self.policy.check(self.backend.frontmost()["bundle_id"])
                        if name == "type_text":
                            self.backend.type_text(args["text"])
                        else:
                            self.backend.key(args["key"], args.get("modifiers", []))
                        ok = True
                    result = {"ok": bool(ok), "observation_invalidated": True}
            result.setdefault("ok", True)
        except Exception as exc:
            result = {
                "ok": False,
                "error": {"code": getattr(exc, "code", "REQUEST_FAILED"), "message": str(exc)},
            }
        return result
