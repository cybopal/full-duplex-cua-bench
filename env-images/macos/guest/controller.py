"""Text-only AX profile: bounded live pages, explicit state, checked semantic actions."""

from collections import deque
import time
import uuid
from guest.ax_core import AXController, AXError
from guest.native import AX_VERSION, AX_PROFILE_CAPABILITIES, utf16_length, utf16_slice

CHILDREN = ("AXChildren", "AXContents", "AXRows")
from guest.screen import screen_geometry
from guest.geometry import element_geometry, drag_coordinates
from guest.ax import COORDINATE_NOTE, VISIBILITY_NOTE

from copy import deepcopy
from guest.ax import snapshot, snapshot_size, line

MAX_REFS = 20000


class Controller(AXController):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.expected_bundle_id = None
        self.session = None

    def invalidate(self):
        super().invalidate()
        self.session = None

    def _context(self, expected, wait_s):
        if hasattr(self.backend, "ax1_context"):
            return self.backend.ax1_context(expected, wait_s)
        app, roots = self.backend.roots()  # Pure fake backends used by original tests.
        return (
            app,
            roots,
            {"target_matches": not expected or app["bundle_id"] == expected, "expected_bundle_id": expected},
            None,
            roots[0] if roots else None,
        )

    def _register(self, node):
        s = self.session
        if node not in s["ids"]:
            if len(s["refs"]) >= MAX_REFS:
                raise AXError(
                    "AX_SESSION_LIMIT",
                    "20,000 IDs reached; start a new observation on a narrower subtree/window",
                )
            number = len(s["refs"]) + 1
            s["ids"][node] = number
            s["refs"][number] = node
            s["identities"][number] = self.identity(node)
        return s["ids"][node]

    def _validate(self, observation_id, ids=(), *, captured_details=False):
        s = self.session
        if not s or s["id"] != observation_id or time.monotonic() - s["time"] > self.lease_s:
            self.invalidate()
            raise AXError("STALE_OBSERVATION", "Observation expired; observe again")
        app = self.backend.frontmost()
        self.policy.check(app["bundle_id"])
        if app != s["app"]:
            self.invalidate()
            raise AXError("STALE_OBSERVATION", "Foreground application changed")
        if hasattr(self.backend, "ax1_window"):
            window = self.backend.ax1_window(s["app"])
            if window != s["window"]:
                self.invalidate()
                raise AXError("STALE_OBSERVATION", "Focused window changed")
        if screen_geometry(self.backend.screen_info()) != s["screen"]:
            self.invalidate()
            raise AXError("STALE_SCREEN", "Display changed; observe again")
        try:
            for number in ids:
                # A captured unknown role is data, not evidence that its lease
                # expired. Only cached details may read it; live reads/actions
                # still require a nonempty role. All identity/context checks stay.
                captured_null = (
                    captured_details
                    and number in s.get("details", {})
                    and s["identities"].get(number, (False,))[0] is None
                )
                if (
                    number not in s["refs"]
                    or (not s["identities"][number][0] and not captured_null)
                    or self.identity(s["refs"][number]) != s["identities"][number]
                ):
                    raise ValueError("Element missing or changed")
        except Exception as exc:
            self.invalidate()
            raise AXError("STALE_OBSERVATION", "Element missing or changed; observe again") from exc
        return s

    def _row(self, node, parent=None, depth=0):
        number = self._register(node)
        errors = []
        try:
            attrs = (
                self.backend.ax1_details(node)
                if hasattr(self.backend, "ax1_details")
                else self.backend.attributes(node)
            )
        except AXError as exc:
            attrs = self.backend.attributes(node)
            errors.append({"code": exc.code, "message": str(exc)})
        row = {"id": number, "parent_id": parent, "depth": depth}
        for key in (
            "role",
            "title",
            "description",
            "value",
            "enabled",
            "focused",
            "selected",
            "editable",
            "selected_text",
            "selected_text_range",
            "character_count",
            "actions",
            "writable_attributes",
        ):
            value = attrs.get(key)
            if key in ("value", "selected_text") and attrs.get("secure"):
                value = None
                row["secure_text_redacted"] = True
            if isinstance(value, str) and utf16_length(value) > 1000:
                end = 1000
                try:
                    short = utf16_slice(value, 0, end)
                except AXError:
                    short = utf16_slice(value, 0, end - 1)
                row[key + "_truncated"] = True
                row[key + "_utf16_length"] = utf16_length(value)
                value = short
            # Whitelist fields; geometry is decoded separately, never serialize opaque AXValue objects.
            if isinstance(value, (str, bool, int, float, type(None))):
                row[key] = value
            elif key in ("actions", "writable_attributes"):
                row[key] = [str(v) for v in value]
            elif key == "selected_text_range" and isinstance(value, dict):
                row[key] = {k: value[k] for k in ("start", "end", "unit") if k in value}
            else:
                row[key] = None
                errors.append({"code": "NON_SCALAR_ATTRIBUTE", "message": key})
        row.update(element_geometry(self.backend, node, self.session["screen"]))
        if row.get("actions") is None:
            row["capabilities_unavailable"] = True
        selections = {}
        for name in attrs.get("selection_attributes", []):
            try:
                values, count = self.backend.ax1_child_page(node, name, 0, 100)
                selections[name] = {
                    "ids": [self._register(n) for n in values],
                    "count": count,
                    "next_offset": 100 if count > 100 else None,
                }
            except AXError as exc:
                errors.append({"code": exc.code, "message": str(exc)})
        if selections:
            row["selection"] = selections
        if errors:
            row["read_errors"] = errors
        return row

    def _children(self, node, attribute, offset, limit):
        if hasattr(self.backend, "ax1_child_page"):
            return self.backend.ax1_child_page(node, attribute, offset, limit)
        if attribute != "AXChildren":
            return [], 0
        values, incomplete = self.backend.children(node, MAX_REFS)
        if incomplete:
            raise AXError("AX_READ_FAILED", "Fake backend child list exceeds supported limit")
        return values[offset : offset + limit], len(values)

    def _page_result(self, rows, omitted, errors, focus, cursor, budgeting=False):
        s = self.session
        deferred = list(omitted)
        for node, parent, depth, attribute, offset in list(s["pending"])[:16]:
            deferred.append(
                {
                    "element_id": (s["ids"].get(node, MAX_REFS) if budgeting else self._register(node)),
                    "parent_id": parent,
                    "attribute": attribute,
                    "offset": offset,
                    "reason": "page_or_time_limit",
                }
            )
        return {
            "version": AX_VERSION,
            "profile_capabilities": dict(AX_PROFILE_CAPABILITIES),
            "screen": s["screen"],
            "coordinate_note": COORDINATE_NOTE,
            "visibility_note": VISIBILITY_NOTE,
            "app": s["app"],
            **s["status"],
            "scope": "focused foreground window (main-window fallback) plus its application menu bar",
            "window_root_id": self._register(s["window"]) if s["window"] is not None else None,
            "observation_id": s["id"],
            "lease_seconds": self.lease_s,
            "elements": rows,
            "element_count": len(rows),
            "next_cursor": cursor,
            "truncated": bool(deferred or errors),
            "unexpanded_subtrees": deferred,
            "pending_count": len(s["pending"]),
            "unexpanded_list_truncated": len(s["pending"]) > 16,
            "read_errors": errors,
            "native_read_errors": dict(getattr(self.backend, "read_errors", {})),
            "focused_element": focus,
            "selected_element_ids_in_page": [r["id"] for r in rows if r.get("selected")],
            "selection_scope": "selected flags in this page plus each container selection; use read_selection for remaining selected IDs",
            "consistency": "live pages, not an atomic snapshot; app/window/identity/count changes invalidate references",
        }

    def _page(self, max_nodes, max_depth):
        s = self.session
        if screen_geometry(self.backend.screen_info()) != s["screen"]:
            self.invalidate()
            raise AXError("STALE_SCREEN", "Display changed; start a new observation")
        # Read focus once into a private registration table for budget accounting;
        # ordinary traversal remains responsible for public ID ordering.
        focus = None
        if s["focus"] is not None:
            scratch = dict(s, refs=dict(s["refs"]), ids=dict(s["ids"]), identities=dict(s["identities"]))
            self.session = scratch
            try:
                focus = self._row(s["focus"])
            finally:
                self.session = s
            focus["id"] = MAX_REFS  # longest possible ID, replaced on commit
        rows, omitted, errors = [], [], []
        started = time.monotonic()
        accepted = 0
        row_chars = 0
        while s["pending"] and len(rows) < max_nodes and time.monotonic() - started < 4:
            # A whole traversal item is transactional: overflowing metadata must
            # not consume the item or cursor. Registration is harmless/read-only.
            pending = deque(s["pending"])
            counts = dict(s["counts"])
            sizes = len(rows), len(omitted), len(errors)
            previous_row_chars = row_chars
            item = s["pending"].popleft()
            node, parent, depth, attribute, offset = item
            added_seen = False
            if attribute is None:
                if node in s["seen"]:
                    continue
                if depth > max_depth:
                    number = self._register(node)
                    omitted.append(
                        {
                            "element_id": number,
                            "parent_id": parent,
                            "reason": "depth_limit",
                            "resume": "observe with this root_id and observation_id",
                        }
                    )
                else:
                    row = self._row(node, parent, depth)
                    s["seen"].add(node)
                    added_seen = True
                    rows.append(row)
                    row_chars += len(line(row)) + 1
                    errors.extend({"element_id": row["id"], **e} for e in row.get("read_errors", []))
                    for name in reversed(CHILDREN):
                        s["pending"].appendleft((node, row["id"], depth + 1, name, 0))
            else:
                try:
                    values, count = self._children(node, attribute, offset, min(32, max_nodes - len(rows)))
                    key = (node, attribute)
                    old_count = s["counts"].setdefault(key, count)
                    if old_count != count:
                        raise AXError("UNSTABLE_OBSERVATION", "Children count changed; restart observation")
                    if offset + len(values) < count:
                        s["pending"].appendleft((node, parent, depth, attribute, offset + len(values)))
                    for child in reversed(values):
                        s["pending"].appendleft((child, parent, depth, None, 0))
                except AXError as exc:
                    if exc.code == "UNSTABLE_OBSERVATION":
                        self.invalidate()
                        raise
                    errors.append(
                        {
                            "element_id": parent,
                            "attribute": attribute,
                            "offset": offset,
                            "code": exc.code,
                            "message": str(exc),
                        }
                    )
                    omitted.append(
                        {
                            "element_id": parent,
                            "attribute": attribute,
                            "offset": offset,
                            "reason": "read_error",
                            "resume": "retry subtree observation",
                        }
                    )
            # Count EVERYTHING, including preview metadata, focus, escaped text,
            # header, full cursor and both markers. Leave 1000 chars for filters
            # and final native-read bookkeeping; the host still checks 40k.
            candidate = self._page_result(
                rows, omitted, errors, focus, "0" * 32 if s["pending"] else None, budgeting=True
            )
            if snapshot_size(candidate, row_chars) > 39000:
                s["pending"] = pending
                s["counts"] = counts
                row_chars = previous_row_chars
                if added_seen:
                    s["seen"].remove(node)
                del rows[sizes[0] :]
                del omitted[sizes[1] :]
                del errors[sizes[2] :]
                if not accepted:
                    raise AXError(
                        "AX_RESPONSE_LIMIT",
                        "A single traversal item plus metadata exceeds text_limit; narrow the subtree",
                    )
                break
            accepted += 1
        if self.backend.frontmost() != s["app"] or (
            hasattr(self.backend, "ax1_window") and self.backend.ax1_window(s["app"]) != s["window"]
        ):
            self.invalidate()
            raise AXError("UNSTABLE_OBSERVATION", "Foreground changed while reading page")
        if focus is not None:
            focus["id"] = self._register(s["focus"])
            # Selection IDs in the scratch focus record need real registration.
            for attribute, selection in focus.get("selection", {}).items():
                selection["ids"] = [self._register(scratch["refs"][i]) for i in selection["ids"]]
        if screen_geometry(self.backend.screen_info()) != s["screen"]:
            self.invalidate()
            raise AXError("STALE_SCREEN", "Display changed during observation")
        cursor = uuid.uuid4().hex if s["pending"] else None
        result = self._page_result(rows, omitted, errors, focus, cursor)
        if len(snapshot(result)) > 40000:
            # No cursor has been published/consumed. Never silently clip content.
            raise AXError("AX_RESPONSE_LIMIT", "Required observation metadata exceeds text_limit")
        s["time"] = time.monotonic()
        s["cursor"] = cursor
        s.setdefault("details", {}).update({r["id"]: deepcopy(r) for r in rows})
        if focus is not None:
            s["details"].setdefault(focus["id"], deepcopy(focus))
        s["focus_details"] = deepcopy(focus)
        return result

    def observe(
        self,
        max_nodes=100,
        max_depth=20,
        expected_bundle_id=None,
        observation_id=None,
        root_id=None,
        cursor=None,
        wait_s=2,
    ):
        with self.lock, self.native_lock:
            if observation_id:
                s = self._validate(observation_id, [root_id] if root_id else [])
                if expected_bundle_id and expected_bundle_id != s["app"]["bundle_id"]:
                    raise AXError("TARGET_MISMATCH", "Continuation expected application differs")
                if cursor:
                    if cursor != s["cursor"]:
                        raise AXError("STALE_CURSOR", "Use the latest next_cursor or restart observation")
                elif root_id:
                    s.update(
                        pending=deque([(s["refs"][root_id], None, 0, None, 0)]),
                        seen=set(),
                        counts={},
                        details={},
                        focus_details=None,
                    )
                    s["id"] = uuid.uuid4().hex
                else:
                    raise AXError("INVALID_ARGUMENT", "Continuation needs cursor or root_id")
                return self._page(max_nodes, max_depth)
            self.invalidate()
            expected = expected_bundle_id or self.expected_bundle_id
            if hasattr(self.backend, "begin_observation"):
                self.backend.begin_observation()
            app, roots, status, focus, window = self._context(expected, wait_s)
            self.policy.check(app["bundle_id"])
            if not status["target_matches"]:
                return {
                    "ok": False,
                    "version": AX_VERSION,
                    "profile_capabilities": dict(AX_PROFILE_CAPABILITIES),
                    "app": app,
                    **status,
                    "elements": [],
                    "error": {
                        "code": "TARGET_MISMATCH",
                        "message": "Activate expected app and observe again",
                    },
                    "observation_id": None,
                }
            self.expected_bundle_id = expected or app["bundle_id"]
            status["expected_bundle_id"] = self.expected_bundle_id
            status["target_source"] = (
                "explicit_or_remembered" if expected else "initial_foreground_assumption"
            )
            if not expected:
                status["target_note"] = (
                    "No target was supplied; current foreground is assumed. Use activate_app or expected_bundle_id to specify the intended app."
                )
            self.session = {
                "id": uuid.uuid4().hex,
                "time": time.monotonic(),
                "app": app,
                "window": window,
                "screen": screen_geometry(self.backend.screen_info()),
                "status": status,
                "focus": focus,
                "refs": {},
                "ids": {},
                "identities": {},
                "seen": set(),
                "counts": {},
                "pending": deque((n, None, 0, None, 0) for n in roots),
                "cursor": None,
            }
            try:
                return self._page(max_nodes, max_depth)
            except Exception:
                self.invalidate()
                raise

    def peek(self, max_nodes=500, max_depth=20):
        # Existing evaluator-side read-only peeks retain their original behavior and cannot create AX leases.
        return super().peek(max_nodes, max_depth)

    def read_text(self, observation_id, element_id, start=0, length=4000, details=False):
        with self.lock, self.native_lock:
            s = self._validate(observation_id, [element_id], captured_details=details)
            if details:
                row = s.get("details", {}).get(element_id)
                source = "captured observation row; live identity validated"
                if row is None:
                    row = self._row(s["refs"][element_id])
                    source = "live row for a registered, not-yet-emitted ID; identity validated"
                result = {
                    "observation_id": observation_id,
                    "element": deepcopy(row),
                    "details_source": source,
                }
                focus = s.get("focus_details")
                if focus and focus["id"] == element_id:
                    result["focused_element"] = deepcopy(focus)
                s["time"] = time.monotonic()
                return result
            value, total = self.backend.ax1_text(s["refs"][element_id], start, start + length)
            end = start + utf16_length(value)
            s["time"] = time.monotonic()
            return {
                "element_id": element_id,
                "text": value,
                "start": start,
                "end": end,
                "total_utf16_length": total,
                "next_start": end if end < total else None,
                "unit": "utf16",
            }

    def read_selection(self, observation_id, element_id, attribute="AXSelectedChildren", offset=0, limit=100):
        with self.lock, self.native_lock:
            s = self._validate(observation_id, [element_id])
            node = s["refs"][element_id]
            if attribute not in self.backend.ax1_names(node):
                raise AXError("AX_UNSUPPORTED", attribute + " is not exposed on this container")
            values, count = self._children(node, attribute, offset, limit)
            rows = [self._summary(n) for n in values]
            s["time"] = time.monotonic()
            return {
                "elements": rows,
                "count": count,
                "offset": offset,
                "next_offset": offset + len(values) if offset + len(values) < count else None,
                "observation_id": observation_id,
                "screen": s["screen"],
                "coordinate_note": COORDINATE_NOTE,
            }

    def semantic(self, name, observation_id, **args):
        with self.lock, self.native_lock:
            ids = args.get("element_ids") or [args.get("element_id")]
            if name == "drag_drop":
                ids = [args["source_id"], args["target_id"]]
            s = self._validate(observation_id, ids)
            nodes = [s["refs"][i] for i in ids]
            try:
                if name == "drag_drop":
                    screen = screen_geometry(self.backend.screen_info())
                    if screen != s["screen"]:
                        raise AXError("STALE_SCREEN", "Display changed; observe again before dragging")
                    geometry = [element_geometry(self.backend, n, screen) for n in nodes]
                    coordinates, start, end = drag_coordinates(
                        screen, *geometry, args["placement"], args.get("axis", "vertical")
                    )
                    if screen_geometry(self.backend.screen_info()) != screen:
                        raise AXError("STALE_SCREEN", "Display changed while resolving drag coordinates")
                    self._validate(observation_id, ids)
                    self.backend.pointer("drag", start, to_point=end, duration_s=args.get("duration_s", 0.4))
                    result = {
                        "ok": True,
                        "via": "coordinate_drag",
                        "coordinates": coordinates,
                        "native_coordinates": {"from": list(start), "to": list(end)},
                        "source_bounds": geometry[0]["bounds"],
                        "target_bounds": geometry[1]["bounds"],
                        "placement": args["placement"],
                        "axis": args.get("axis", "vertical"),
                        "placement_verified": False,
                        "note": "Mouse events sent; re-observe to verify placement. Occlusion is unknown.",
                    }
                elif name == "select_many":
                    actual, matched, attribute = self.backend.ax1_select_many(nodes, args["mode"])
                    rows = [self._summary(n) for n in actual[:100]]
                    result = {
                        "ok": matched,
                        "selected_elements": rows,
                        "selection_count": len(actual),
                        "selection_truncated": len(actual) > 100,
                        "attribute": attribute,
                    }
                    if not matched:
                        result["error"] = {
                            "code": "AX_VERIFY_FAILED",
                            "message": "Actual selected set differs from requested set",
                        }
                elif name == "select_text_range":
                    result = self.backend.ax1_select_text(
                        nodes[0], **{k: v for k, v in args.items() if k != "element_id"}
                    )
                    if len(result["selected_text"]) > 4000:
                        result["selected_text_utf16_length"] = utf16_length(result["selected_text"])
                        result["selected_text"] = result["selected_text"][:4000]
                        result["selected_text_truncated"] = True
                elif name == "scroll_element":
                    before = self._visible(nodes[0])
                    via = self.backend.ax1_scroll(nodes[0], args["direction"], args.get("amount", 1))
                    deadline = time.monotonic() + 0.5
                    after = self._visible(nodes[0])
                    while after == before and time.monotonic() < deadline:
                        time.sleep(0.05)
                        after = self._visible(nodes[0])
                    result = {
                        "ok": after != before,
                        "via": via,
                        "before": before,
                        "after": after,
                        "content_changed": after != before,
                    }
                    if after == before:
                        result["error"] = {
                            "code": "AX_NO_OBSERVABLE_CHANGE",
                            "message": "Native scroll returned success but visible AX contents did not change (boundary, delayed update, or unexposed visibility)",
                        }
                else:
                    details = None
                    if hasattr(self.backend, "ax1_perform"):
                        details = self.backend.ax1_perform(nodes[0], args["action"], args.get("value"))
                    elif not self.backend.act(nodes[0], args["action"], args.get("value")):
                        raise AXError("AX_ACTION_FAILED", "Backend rejected operation")
                    result = {"ok": True, "via": "AX", **(details or {})}
                if self.backend.frontmost() != s["app"]:
                    result["foreground_changed"] = True
                result.update(
                    observation_invalidated=True, returned_ids="descriptive only; observe again before acting"
                )
                return result
            finally:
                self.invalidate()

    def _summary(self, node, include_geometry=True):
        row = self._row(node)
        result = {k: row.get(k) for k in ("id", "role", "title", "description", "value", "selected")}
        if include_geometry:
            result.update({k: row[k] for k in ("bounds", "geometry_status", "geometry_reason", "visibility")})
        for key in ("title", "description", "value"):
            if isinstance(result[key], str) and len(result[key]) > 60:
                result[key] = result[key][:60]
                result[key + "_truncated"] = True
        return result

    def _visible(self, node):
        names = self.backend.ax1_names(node)
        attr = next((n for n in ("AXVisibleChildren", "AXVisibleRows") if n in names), None)
        if attr is None:
            raise AXError(
                "AX_UNSUPPORTED",
                "Container lacks AXVisibleChildren/AXVisibleRows; cannot verify visible-content change",
            )
        children, total = self._children(node, attr, 0, 24)
        # Values/titles read back as well: a virtualized row may keep its native identity.
        return {
            "attribute": attr,
            "count": total,
            "elements": [self._summary(n, include_geometry=False) for n in children],
            "truncated": total > 24,
            "comparison_scope": "first 24 visible items and total count; no change here does not prove no scrolling",
        }

    def action(self, observation_id, element_id, action, value=None):
        return self.semantic(
            "element_action", observation_id, element_id=element_id, action=action, value=value
        )
