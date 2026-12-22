"""Serialize native operations on a long-lived observation lease."""

import os
from pathlib import Path
import threading
import time

from guest.catalog import POINTER_NAMES, validate
from guest.ax_core import AppPolicy, AXError
from guest.screen import screen_geometry, to_native
from guest.controller import Controller


class Desktop:
    def __init__(self, backend, deny, log):
        self.backend, self.log = backend, log
        self.policy = AppPolicy(deny)
        self.ax = Controller(backend, self.policy, include_geometry=False)
        self.guard_lock = threading.RLock()
        self.seen_violations = set()
        self.violations = []
        self.monitor_failures = self.last_monitor_log = 0
        self.last_inventory = None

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

    def call(self, name, args):
        try:
            validate(name, args)
            if name == "say":
                raise ValueError("say belongs to host")
            with self.ax.lock:
                self.guard()
                return self._dispatch(name, args)
        except Exception as exc:
            return {
                "ok": False,
                "error": {"code": getattr(exc, "code", "REQUEST_FAILED"), "message": str(exc)},
            }

    def _dispatch(self, name, args):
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
        return result
