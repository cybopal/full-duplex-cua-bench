#!/usr/bin/env python3
"""Internal accessibility client for setup and collection."""

import time
from pathlib import Path

from .ax_service import Service
from .mac_backend import MacBackend


def read_delays(bundle, collecting):
    # Preserve the first four reads. Music has recovered after eight consecutive
    # unstable observations. Restart at page one on every retry.
    if collecting and bundle == "com.apple.Music":
        return (0.5, 0.5, 0.5, 1.0, 1.5, 2.0, 2.0, 2.0)
    return (0.5, 0.5, 0.5)


def transient_read(errors, native):
    """Retry a whole read only when every non-optional error is transient."""
    codes = set()
    for error in errors:
        if error.get("code") == "UNSTABLE_OBSERVATION":
            # AX1 can also report instability on an individual selection row.
            codes.add("UNSTABLE_OBSERVATION")
            continue
        message = str(error.get("message", ""))
        if error.get("code") != "AX_READ_FAILED" or not message.endswith((": -25202", ": -25204")):
            return None
        codes.add(message[-6:])
    for key in native:
        if not key.startswith(("attribute_-25204_", "attribute_-25202_")):
            return None
        codes.add(key.split("_")[1])
    return next((code for code in ("-25204", "-25202", "UNSTABLE_OBSERVATION") if code in codes), None)


def read_failure(response):
    # Keep RuntimeError and its exact wire text for the validation classifier.
    exc = RuntimeError(str(response))
    error = response.get("error") or {}
    exc.ax_code = error.get("code")
    exc.transient_read = transient_read([error], {})
    return exc


class ProbeClient:
    def __init__(self, log_path):
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        self.svc = Service(MacBackend(), log_path)
        self.log_path = log_path
        self.last_obs = None

    def call(self, tool, **kwargs):
        for attempt in range(4):
            r = self.svc.call(tool, kwargs)
            err = r.get("error") if isinstance(r, dict) else None
            msg = str((err or {}).get("message") or "")
            ps_timeout = "Command '['/bin/ps', '-axo', 'pid=']' timed out after 2 seconds"
            if (
                (not r.get("ok"))
                and (err or {}).get("code") == "REQUEST_FAILED"
                and msg == ps_timeout
                and attempt < 3
            ):
                time.sleep(1.0)
                continue
            return r
        return r

    def activate(self, bundle_id, wait=1.5):
        r = self.call("activate_app", bundle_id=bundle_id)
        if wait:
            time.sleep(wait)
        return r

    def reactivate_running(self, bundle):
        """Collection recovery must never open a URL or relaunch a quit app."""
        self.svc.policy.check(bundle)
        backend = self.svc.backend
        ak = backend.AK
        apps = ak.NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle)
        if len(apps) != 1 or not apps[0].activateWithOptions_(ak.NSApplicationActivateIgnoringOtherApps):
            raise RuntimeError("Cannot reactivate running application: " + bundle)
        target = {"bundle_id": bundle, "pid": int(apps[0].processIdentifier())}
        for _ in range(10):
            time.sleep(0.15)
            if backend.frontmost() == target:
                return
        raise RuntimeError("Target application did not become foreground: " + bundle)

    def open_file(self, path, wait=1.5):
        r = self.call("open_file", path=str(path))
        if wait:
            time.sleep(wait)
        return r

    def observe(
        self,
        expected_bundle_id=None,
        max_nodes=500,
        max_depth=35,
        wait_s=1.0,
        root_id=None,
        observation_id=None,
        cursor=None,
    ):
        kw = {"max_nodes": max_nodes, "max_depth": max_depth, "wait_s": wait_s}
        if expected_bundle_id:
            kw["expected_bundle_id"] = expected_bundle_id
        if root_id is not None:
            kw["root_id"] = root_id
        if observation_id is not None:
            kw["observation_id"] = observation_id
        if cursor is not None:
            kw["cursor"] = cursor
        r = self.call("observe", **kw)
        self.last_obs = r
        return r

    def observe_all(self, expected_bundle_id=None, max_depth=35, max_pages=10, *, collecting=False):
        """Paginate through observe to get all nodes in foreground window + menu bar."""
        delays = read_delays(expected_bundle_id, collecting)

        reactivations = 0

        def retry(page, attempt):
            nonlocal reactivations
            error = page.get("error") or {}
            code = error.get("code")
            if attempt < len(delays):
                if collecting and expected_bundle_id and code == "TARGET_MISMATCH" and reactivations < 3:
                    reactivations += 1
                    self.reactivate_running(expected_bundle_id)
                    return
                if (
                    code == "UNSTABLE_OBSERVATION"
                    or collecting
                    and (code == "STALE_OBSERVATION" or transient_read([error], {}))
                ):
                    time.sleep(delays[attempt])
                    return
            raise read_failure(page)

        for attempt in range(len(delays) + 1):
            first = self.observe(expected_bundle_id=expected_bundle_id, max_nodes=500, max_depth=max_depth)
            if not first.get("ok"):
                retry(first, attempt)
                continue
            nodes = list(first.get("elements") or [])
            obs_id = first.get("observation_id")
            cursor = first.get("next_cursor")
            all_pages = [first]
            seen_cursors = set()
            pages = 1
            unstable = False
            while cursor and pages < max_pages:
                if cursor in seen_cursors:
                    raise RuntimeError("AX pagination did not progress")
                seen_cursors.add(cursor)
                nxt = self.observe(observation_id=obs_id, cursor=cursor, max_nodes=500, max_depth=max_depth)
                if not nxt.get("ok"):
                    retry(nxt, attempt)
                    unstable = True
                    break
                nodes.extend(nxt.get("elements") or [])
                all_pages.append(nxt)
                cursor = nxt.get("next_cursor")
                pages += 1
            if unstable:
                continue
            if cursor:
                raise RuntimeError("AX pagination incomplete")
            # Match the later batch's strict optional-attribute policy. Live
            # Fix 5 must not erase permission errors or missing AXChildren.
            real_omitted = []
            read_errors = []
            native_errors = {}
            depth_limited = False
            truncated = False
            ids = set()
            node_roles = {n.get("id"): n.get("role") for n in nodes}
            nodes_by_id = {n.get("id"): n for n in nodes}
            for page in all_pages:
                if not obs_id or page.get("observation_id") != obs_id:
                    raise RuntimeError("AX observation identity changed")
                omitted = page.get("unexpanded_subtrees") or []
                errors = page.get("read_errors") or []
                rows = page.get("elements") or []
                row_errors = [e for n in rows for e in n.get("read_errors", [])]
                menu_errors = [
                    e
                    for e in errors
                    if (
                        help_search_children_error(e, nodes_by_id)
                        or menubar_leaf_children_error(e, nodes_by_id)
                    )
                ]
                menu_errors.extend(
                    e
                    for n in rows
                    for e in n.get("read_errors", [])
                    if e.get("element_id") == n.get("id")
                    and (
                        help_search_children_error(e, nodes_by_id)
                        or menubar_leaf_children_error(e, nodes_by_id)
                    )
                )
                read_errors.extend(errors)
                read_errors.extend(e for e in row_errors if e not in errors)
                native = page.get("native_read_errors") or {}
                native_errors.update(native)
                for item in omitted:
                    unsupported = item.get("reason") == "read_error" and any(
                        e.get("attribute") == item.get("attribute")
                        and e.get("element_id") == item.get("element_id")
                        and e.get("offset") == item.get("offset")
                        and (
                            (
                                item.get("attribute") in ("AXContents", "AXChildren")
                                and optional_attribute_error(e, node_roles)
                            )
                            or e in menu_errors
                        )
                        for e in errors + menu_errors
                    )
                    if item.get("reason") != "page_or_time_limit" and not unsupported:
                        real_omitted.append(item)
                bad_errors = [
                    e for e in errors if not (optional_attribute_error(e, node_roles) or e in menu_errors)
                ]
                bad_errors.extend(
                    e
                    for n in rows
                    for e in n.get("read_errors", [])
                    if not (
                        optional_attribute_error(e, node_roles)
                        or (
                            e.get("element_id") == n.get("id")
                            and (
                                help_search_children_error(e, nodes_by_id)
                                or menubar_leaf_children_error(e, nodes_by_id)
                            )
                        )
                    )
                )
                bad_native = {
                    k: v
                    for k, v in native.items()
                    if k
                    not in (
                        "attribute_-25200_AXDescription",
                        "attribute_-25200_AXSubrole",
                        "attribute_-25200_AXValue",
                    )
                }
                if bad_errors or bad_native:
                    if collecting:
                        retryable = transient_read(bad_errors, bad_native)
                    else:
                        retryable = all(
                            str(e.get("message", "")).endswith((": -25202", ": -25204")) for e in bad_errors
                        ) and all(
                            k.startswith(("attribute_-25204_", "attribute_-25202_")) for k in bad_native
                        )
                    if retryable and attempt < len(delays):
                        unstable = True
                        break
                    raise RuntimeError("AX tree truncated: read errors " + str(bad_errors or bad_native))
                depth_limited |= bool(page.get("depth_limited")) or any(
                    x.get("reason") == "depth_limit" for x in omitted
                )
                # A final pending subtree or unexplained truncation is not a
                # successfully exhausted page, even when no cursor is returned.
                pending = [x for x in omitted if x.get("reason") == "page_or_time_limit"]
                truncated |= bool((pending or page.get("pending_count")) and not page.get("next_cursor"))
                truncated |= bool(page.get("truncated") and not (omitted or errors or row_errors))
                for n in rows:
                    if n["id"] in ids:
                        raise RuntimeError("AX duplicate element across pages")
                    ids.add(n["id"])
            if unstable:
                time.sleep(delays[attempt] if collecting else 0.4)
                continue
            merged = dict(first)
            merged["elements"] = nodes
            merged["element_count"] = len(nodes)
            merged["next_cursor"] = None
            merged["unexpanded_subtrees"] = real_omitted
            merged["read_errors"] = read_errors
            merged["native_read_errors"] = native_errors
            merged["pending_count"] = 0
            merged["unexpanded_list_truncated"] = False
            merged["depth_limited"] = depth_limited
            merged["truncated"] = bool(depth_limited or real_omitted or truncated)
            return merged, nodes
        raise RuntimeError("AX observation unstable after retries")

    def elem_act(self, obs_id, element_id, action="press", value=None, wait=0.6):
        kw = {"observation_id": obs_id, "element_id": element_id, "action": action}
        if value is not None:
            kw["value"] = value
        r = self.call("element_action", **kw)
        if wait:
            time.sleep(wait)
        return r

    def press_key(self, key, modifiers=None, wait=0.5):
        kw = {"key": key}
        if modifiers:
            kw["modifiers"] = modifiers
        r = self.call("press_key", **kw)
        if wait:
            time.sleep(wait)
        return r

    def type_text(self, text, wait=0.4):
        r = self.call("type_text", text=text)
        if wait:
            time.sleep(wait)
        return r

    def _screen_id(self):
        if self.last_obs and isinstance(self.last_obs.get("screen"), dict):
            return self.last_obs["screen"].get("screen_id") or "main"
        return "main"

    def click(self, x, y, wait=0.5):
        r = self.call("click", screen_id=self._screen_id(), x=x, y=y)
        if wait:
            time.sleep(wait)
        return r

    def double_click(self, x, y, wait=0.5):
        r = self.call("double_click", screen_id=self._screen_id(), x=x, y=y)
        if wait:
            time.sleep(wait)
        return r

    def right_click(self, x, y, wait=0.5):
        r = self.call("right_click", screen_id=self._screen_id(), x=x, y=y)
        if wait:
            time.sleep(wait)
        return r

    def drag_drop(self, obs_id, source_id, target_id, placement="inside", duration_s=0.4, wait=0.8):
        r = self.call(
            "drag_drop",
            observation_id=obs_id,
            source_id=source_id,
            target_id=target_id,
            placement=placement,
            duration_s=duration_s,
        )
        if wait:
            time.sleep(wait)
        return r

    def read_text(self, obs_id, element_id, start=0, length=4000):
        return self.call(
            "read_element_text", observation_id=obs_id, element_id=element_id, start=start, length=length
        )

    def select_text_range(self, obs_id, element_id, **kwargs):
        return self.call("select_text_range", observation_id=obs_id, element_id=element_id, **kwargs)


def menubar_leaf_children_error(error, nodes_by_id):
    """Batch-five File/Share exception; retain the stricter Help rule below."""
    if error.get("code") != "AX_READ_FAILED":
        return False
    el = nodes_by_id.get(error.get("element_id"))
    if not el:
        return False
    ancestors = []
    cur = el
    for _ in range(32):
        ancestors.append(cur)
        pid = cur.get("parent_id")
        if pid is None or pid not in nodes_by_id:
            break
        cur = nodes_by_id[pid]
    # Never turn window, editor or dialog loss into a menu warning.
    if any(
        a.get("role") in ("AXWindow", "AXSheet", "AXDialog", "AXPopover", "AXTextArea")
        or a.get("subrole") == "AXDialog"
        for a in ancestors
    ):
        return False
    if not any(a.get("role") == "AXMenuBar" for a in ancestors):
        return False
    msg = error.get("message") or ""
    if msg.endswith(": -25204") and any(
        a.get("role") == "AXMenuBarItem" and a.get("title") == "File" for a in ancestors
    ):
        if any(a.get("role") == "AXMenuItem" and a.get("title") == "Share" for a in ancestors):
            return True
        if el.get("role") == "AXMenuItem" and (el.get("title") or "") == "":
            return True
    return False


def help_search_children_error(error, nodes_by_id):
    # Batch-five Fix 1, narrowed to the observed empty-label search leaf at
    # offset 0 under AXMenuItem → AXMenu → AXMenuBarItem('Help') → root AXMenuBar.
    if (
        error.get("code") != "AX_READ_FAILED"
        or error.get("attribute") != "AXChildren"
        or error.get("message") != "AXChildren page failed: -25200"
        or error.get("offset") != 0
        or error.get("element_id") is None
    ):
        return False
    node = nodes_by_id.get(error["element_id"])
    if not node or node.get("role") != "AXTextField" or node.get("subrole") != "AXSearchField":
        return False
    if node.get("title") not in (None, "") or node.get("description") not in (None, ""):
        return False
    for role in ("AXMenuItem", "AXMenu", "AXMenuBarItem", "AXMenuBar"):
        parent_id = node.get("parent_id")
        node = nodes_by_id.get(parent_id) if parent_id is not None else None
        if not node or node.get("role") != role:
            return False
        if role == "AXMenuItem" and node.get("title") not in (None, ""):
            return False
        if role == "AXMenuBarItem" and node.get("title") != "Help":
            return False
    return node.get("parent_id") is None


def optional_attribute_error(error, node_roles=None):
    """Observed optional-attribute warnings only; structural loss still fails."""
    if error.get("code") == "NON_SCALAR_ATTRIBUTE":
        return True
    if error.get("code") != "AX_READ_FAILED":
        return False
    if (
        error.get("attribute") == "AXChildren"
        and error.get("message") == "AXChildren page failed: -25200"
        and node_roles is not None
        and node_roles.get(error.get("element_id")) == "AXUnknown"
    ):
        return True
    return error.get("message") == "Cannot enumerate actions: -25200" or (
        error.get("attribute") == "AXContents" and error.get("message") == "AXContents count failed: -25200"
    )


def compact_node(n):
    out = {"id": n.get("id"), "role": n.get("role")}
    for k in (
        "subrole",
        "title",
        "description",
        "value",
        "help",
        "enabled",
        "selected",
        "focused",
        "bounds",
        "actions",
        "writable_attributes",
        "parent_id",
    ):
        v = n.get(k)
        if v not in (None, "", [], False):
            if isinstance(v, str) and len(v) > 120:
                v = v[:120] + "…"
            out[k] = v
    return out


def find_nodes(
    nodes,
    role=None,
    title=None,
    title_contains=None,
    desc=None,
    desc_contains=None,
    value_contains=None,
    subrole=None,
):
    res = []
    for n in nodes:
        if role and n.get("role") != role:
            continue
        if subrole and n.get("subrole") != subrole:
            continue
        t = str(n.get("title") or "")
        d = str(n.get("description") or "")
        v = str(n.get("value") or "")
        if title is not None and t != title:
            continue
        if title_contains is not None and title_contains.lower() not in t.lower():
            continue
        if desc is not None and d != desc:
            continue
        if desc_contains is not None and desc_contains.lower() not in d.lower():
            continue
        if value_contains is not None and value_contains.lower() not in v.lower():
            continue
        res.append(n)
    return res


def center_of(node):
    b = node.get("bounds")
    if not b:
        return None
    if isinstance(b, dict):
        x, y, w, h = b.get("x", 0), b.get("y", 0), b.get("width", 0), b.get("height", 0)
    elif isinstance(b, (list, tuple)) and len(b) == 4:
        x, y, w, h = b
    else:
        return None
    return (int(round(x + w / 2)), int(round(y + h / 2)))


def open_menu_item(client, bundle_id, menu_title, item_title, submenu_title=None):
    """Open a top-level menu bar item and press a menu item (or submenu item) purely via AX."""
    obs, nodes = client.observe_all(expected_bundle_id=bundle_id, max_depth=10)
    if not obs.get("ok"):
        return {"ok": False, "step": "obs_menu", "obs": obs}
    obs_id = obs["observation_id"]
    mb_items = find_nodes(nodes, role="AXMenuBarItem", title=menu_title)
    if not mb_items:
        return {
            "ok": False,
            "step": "find_menubar_item",
            "menu_title": menu_title,
            "available": [n.get("title") for n in find_nodes(nodes, role="AXMenuBarItem")],
        }
    r1 = client.elem_act(obs_id, mb_items[0]["id"], "press", wait=0.5)
    # Re-observe menu bar subtree
    obs2, nodes2 = client.observe_all(expected_bundle_id=bundle_id, max_depth=15)
    if not obs2.get("ok"):
        return {"ok": False, "step": "obs_open_menu", "obs": obs2}
    obs_id2 = obs2["observation_id"]
    if submenu_title:
        sub = find_nodes(nodes2, role="AXMenuItem", title=submenu_title)
        if not sub:
            client.press_key("escape", wait=0.3)
            return {
                "ok": False,
                "step": "find_submenu",
                "submenu_title": submenu_title,
                "items": [n.get("title") for n in find_nodes(nodes2, role="AXMenuItem") if n.get("title")],
            }
        client.elem_act(obs_id2, sub[0]["id"], "press", wait=0.5)
        obs2, nodes2 = client.observe_all(expected_bundle_id=bundle_id, max_depth=18)
        obs_id2 = obs2["observation_id"]
    items = find_nodes(nodes2, role="AXMenuItem", title=item_title)
    if not items:
        items = find_nodes(nodes2, role="AXMenuItem", title_contains=item_title)
    if not items:
        client.press_key("escape", wait=0.3)
        return {
            "ok": False,
            "step": "find_menu_item",
            "item_title": item_title,
            "items": [n.get("title") for n in find_nodes(nodes2, role="AXMenuItem") if n.get("title")],
        }
    r2 = client.elem_act(obs_id2, items[0]["id"], "press", wait=0.8)
    return {"ok": r2.get("ok", False), "item": compact_node(items[0]), "result": r2}
