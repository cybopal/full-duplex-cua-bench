"""Pure logic: bounded tree traversal and observation leases. Safe to import on host."""

import hashlib
import json
import threading
import time
import uuid


class AXError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


DEFAULT_DENIED = [
    "com.apple.Terminal",
    "com.googlecode.iterm2",
    "dev.warp.Warp-Stable",
    "com.mitchellh.ghostty",
    "net.kovidgoyal.kitty",
    "org.alacritty",
    "com.github.wez.wezterm",
]


class AppPolicy:
    def __init__(self, extra=()):
        self.denied = {v.casefold() for v in [*DEFAULT_DENIED, *extra]}

    def check(self, bundle):
        if not bundle or bundle.casefold() in self.denied:
            raise AXError(
                "APP_DENIED", "Terminal application or unresolved bundle ID is forbidden: " + str(bundle)
            )


class AXController:
    def __init__(self, backend, policy=None, lease_s=15, include_geometry=False):
        self.include_geometry = include_geometry
        self.backend = backend
        self.policy = policy or AppPolicy()
        self.lease_s = lease_s
        self.lock = threading.RLock()
        self.peek_lock = threading.Lock()
        self.native_lock = threading.RLock()
        self.last = None

    def invalidate(self):
        self.last = None

    def snapshot(self, max_nodes=500, max_depth=20):
        started = time.monotonic()
        if hasattr(self.backend, "begin_observation"):
            self.backend.begin_observation()
        app, roots = self.backend.roots()
        self.policy.check(app["bundle_id"])
        screen = None
        if self.include_geometry:
            from guest.screen import screen_geometry, from_native_rect

            screen = screen_geometry(self.backend.screen_info())
        rows, refs, reasons, seen = [], {}, {}, set()

        def note(kind):
            reasons[kind] = reasons.get(kind, 0) + 1

        def walk(node, depth, parent):
            if node in seen:
                return
            if len(rows) >= max_nodes:
                note("node_limit")
                return
            if depth > max_depth:
                note("depth_limit")
                return
            if time.monotonic() - started > 5:
                note("time_limit")
                return
            seen.add(node)
            number = len(rows) + 1
            try:
                attrs = self.backend.attributes(node)
            except Exception:
                note("attribute_error")
                attrs = {}
            row = {"id": number, "parent_id": parent, "depth": depth}
            for key in ("role", "title", "value", "description", "enabled", "focused", "selected"):
                value = attrs.get(key)
                if not isinstance(value, (str, int, float, bool, type(None))):
                    note("non_scalar_" + key)
                    value = None
                if isinstance(value, str) and len(value) > 2000:
                    note("text_limit")
                    value = value[:2000] + "[TRUNCATED]"
                row[key] = value
            if screen is not None:
                try:
                    row["bounds"] = from_native_rect(screen, self.backend.geometry(node))
                except Exception:
                    row["bounds"] = None
                if row["bounds"] is None:
                    note("geometry_unavailable")
            rows.append(row)
            refs[number] = node
            try:
                children, incomplete = self.backend.children(node, 256)
            except Exception:
                children, incomplete = [], True
            if incomplete:
                note("children_limit_or_error")
            for child in children:
                walk(child, depth + 1, number)

        if len(roots) > 64:
            note("root_limit")
        for root in roots[:64]:
            walk(root, 0, None)
        end_app = self.backend.frontmost()
        if end_app != app:
            raise AXError("UNSTABLE_OBSERVATION", "Foreground changed while observing; observe again")
        for reason, count in getattr(self.backend, "read_errors", {}).items():
            reasons[reason] = reasons.get(reason, 0) + count
        result = {
            "app": app,
            "elements": rows,
            "element_count": len(rows),
            "max_observed_depth": max((r["depth"] for r in rows), default=0),
            "truncated": bool(reasons),
            "incomplete_reasons": reasons,
            "scope": "foreground app windows + menu bar; not whole desktop",
            "duration_s": round(time.monotonic() - started, 6),
        }
        if screen is not None:
            if screen_geometry(self.backend.screen_info()) != screen:
                raise AXError("STALE_SCREEN", "Display changed during observation")
            result["screen"] = screen
        signature = hashlib.sha256(json.dumps([app, rows, reasons], sort_keys=True).encode()).hexdigest()
        return result, refs, signature

    def observe(self, max_nodes=500, max_depth=20):
        with self.lock, self.native_lock:
            self.invalidate()
            result, refs, signature = self.snapshot(max_nodes, max_depth)
            result["observation_id"] = uuid.uuid4().hex
            result["lease_seconds"] = self.lease_s
            self.last = (
                result["observation_id"],
                time.monotonic(),
                refs,
                result["app"],
                {
                    r["id"]: tuple(r.get(k) for k in ("role", "title", "description", "enabled"))
                    for r in result["elements"]
                },
            )
            return result

    def peek(self, max_nodes=500, max_depth=20):
        # Independent native observation state: keyboard waits do not block reads; AX identity/action excludes readers.
        # Pure fake backends may share immutable/test data; production provides a separate view.
        with self.peek_lock, self.native_lock:
            backend = (
                self.backend.observation_backend()
                if hasattr(self.backend, "observation_backend")
                else self.backend
            )
            observer = AXController(backend, self.policy, self.lease_s, self.include_geometry)
            result, _, _ = observer.snapshot(max_nodes, max_depth)
            result["read_only"] = True
            # Bypass numbers are descriptive only, never valid action references.
            result["observation_id"] = None
            return result

    def identity(self, node):
        attrs = self.backend.attributes(node)
        return tuple(
            (v[:2000] + "[TRUNCATED]" if isinstance(v, str) and len(v) > 2000 else v)
            for v in (attrs.get(k) for k in ("role", "title", "description", "enabled"))
        )

    def action(self, observation_id, element_id, action, value=None):
        with self.lock, self.native_lock:
            old = self.last
            self.invalidate()  # Every attempt consumes the lease, even on failure.
            if (
                old is None
                or old[0] != observation_id
                or time.monotonic() - old[1] > self.lease_s
                or element_id not in old[2]
            ):
                raise AXError("STALE_OBSERVATION", "ID expired or unknown. Observe again.")
            node = old[2][element_id]
            try:
                current_app = self.backend.frontmost()
                self.policy.check(current_app["bundle_id"])
                identity = self.identity(node)
                if current_app != old[3] or identity != old[4][element_id] or not identity[0]:
                    raise ValueError("UI changed")
            except Exception as exc:
                raise AXError(
                    "STALE_OBSERVATION", "UI changed or target unavailable; observe again: " + str(exc)
                ) from exc
            if not self.backend.act(node, action, value):
                raise AXError(
                    "AX_ACTION_FAILED", "AX operation unsupported or target no longer valid; observe again"
                )
            return {"ok": True, "via": "AX", "observation_invalidated": True}
