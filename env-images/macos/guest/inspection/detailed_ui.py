"""Window and menu reads with optional-attribute retries."""

import time
from .ui import UI as BaseUI
from .ax_client import read_delays, transient_read


def optional_attribute_error(error):
    """Only observed unsupported optional attributes; never AXChildren loss."""
    if error.get("code") == "NON_SCALAR_ATTRIBUTE":
        return True
    if error.get("code") != "AX_READ_FAILED":
        return False
    return error.get("message") == "Cannot enumerate actions: -25200" or (
        error.get("attribute") == "AXContents" and error.get("message") == "AXContents count failed: -25200"
    )


def menubar_leaf_children_error(error, by_id):
    """Observed macOS 15 native menu-bar leaf read errors only (never AXWindow)."""
    if error.get("code") != "AX_READ_FAILED":
        return False
    el = by_id.get(error.get("element_id"))
    if not el:
        return False
    ancestors = []
    cur = el
    for _ in range(32):
        ancestors.append(cur)
        pid = cur.get("parent_id")
        if pid is None or pid not in by_id:
            break
        cur = by_id[pid]
    if not any(a.get("role") == "AXMenuBar" for a in ancestors):
        return False
    msg = error.get("message") or ""
    if (
        error.get("attribute") == "AXChildren"
        and el.get("role") == "AXTextField"
        and msg == "AXChildren page failed: -25200"
        and any(a.get("role") == "AXMenuBarItem" and a.get("title") == "Help" for a in ancestors)
    ):
        return True
    if msg.endswith(": -25204") and any(
        a.get("role") == "AXMenuBarItem" and a.get("title") == "File" for a in ancestors
    ):
        if any(a.get("role") == "AXMenuItem" and a.get("title") == "Share" for a in ancestors):
            return True
        if el.get("role") == "AXMenuItem" and (el.get("title") or "") == "":
            return True
    return False


class UI(BaseUI):
    def check(self, r):
        # Any checked action invalidates the activation page before it can be
        # reused. The page is only for an immediate, read-only continuation.
        self._activation_page = None
        return super().check(r)

    def _foreground_probe(self):
        # Use the first full-depth page to confirm foreground, then continue its
        # cursor in nodes(). A throwaway shallow probe would consume a page and
        # start a second observation instead of completing this one.
        page = self.c.observe(expected_bundle_id=self.bundle, max_nodes=500, max_depth=50, wait_s=0.5)
        if page.get("ok"):
            self._activation_page = (time.monotonic(), page)
        return page

    def nodes(self):
        delays = read_delays(self.bundle, self.collecting)
        reactivations = 0
        for attempt in range(len(delays) + 1):
            try:
                return self._nodes_once()
            except RuntimeError as exc:
                if attempt == len(delays):
                    raise
                code = getattr(exc, "ax_code", None)
                if (
                    code == "UNSTABLE_OBSERVATION"
                    or str(exc).startswith("AX tree truncated: transient ")
                    or self.collecting
                    and getattr(exc, "transient_read", False)
                ):
                    time.sleep(delays[attempt])
                    continue
                if self.collecting:
                    if code == "TARGET_MISMATCH" and reactivations < 3:
                        reactivations += 1
                        self.c.reactivate_running(self.bundle)
                        continue
                    if code == "STALE_OBSERVATION":
                        time.sleep(delays[attempt])
                        continue
                elif code == "STALE_OBSERVATION" or (
                    code == "TARGET_MISMATCH" and self.bundle in ("md.obsidian", "ai.elementlabs.lmstudio")
                ):
                    self.activate()
                    continue
                raise

    def _nodes_once(self):
        first = None
        nodes = []
        cursor = None
        seen = set()
        ids = set()
        pending = getattr(self, "_activation_page", None)
        self._activation_page = None
        for _ in range(30):
            kw = dict(max_nodes=500, max_depth=50)
            if first is None:
                kw["expected_bundle_id"] = self.bundle
            else:
                kw.update(observation_id=first["observation_id"], cursor=cursor)
            if (
                first is None
                and pending is not None
                and time.monotonic() - pending[0] < min(0.5, pending[1].get("lease_seconds", 0.5))
            ):
                page = self.check(pending[1])
            else:
                page = self.check(self.c.observe(**kw))
            if first is None:
                first = page
            if not first.get("observation_id") or page.get("observation_id") != first["observation_id"]:
                raise RuntimeError("AX observation identity changed")
            omitted = page.get("unexpanded_subtrees") or []
            nxt = page.get("next_cursor")
            errors = page.get("read_errors") or []
            row_errors = [e for n in page.get("elements", []) for e in n.get("read_errors", [])]
            by_id = {n["id"]: n for n in nodes}
            for n in page.get("elements", []):
                by_id[n["id"]] = n
            pending = []
            for item in omitted:
                # AXContents is optional in these trees; AXChildren still must
                # be traversed except for observed macOS 15 Help/Share menu leaves.
                unsupported = item.get("reason") == "read_error" and any(
                    e.get("attribute") == item.get("attribute")
                    and e.get("element_id") == item.get("element_id")
                    and e.get("offset") == item.get("offset")
                    and (
                        (item.get("attribute") == "AXContents" and optional_attribute_error(e))
                        or menubar_leaf_children_error(e, by_id)
                    )
                    for e in errors
                )
                if not unsupported:
                    pending.append(item)
            native = page.get("native_read_errors") or {}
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
            bad = [
                e
                for e in errors + row_errors
                if not (optional_attribute_error(e) or menubar_leaf_children_error(e, by_id))
            ]
            if (
                page.get("depth_limited")
                or bad
                or bad_native
                or any(x.get("reason") != "page_or_time_limit" for x in pending)
                or (pending and not nxt)
                or (page.get("pending_count", 0) and not nxt)
                or (page.get("truncated") and not (omitted or errors or row_errors))
            ):
                if self.collecting:
                    code = transient_read(bad, bad_native)
                    if code:
                        raise RuntimeError("AX tree truncated: transient " + code)
                elif any(
                    code in str(e.get("message", ""))
                    for e in errors + row_errors
                    for code in ("-25204", "-25202")
                ):
                    raise RuntimeError("AX tree truncated: transient -25204")
                raise RuntimeError("AX tree truncated: depth/read/incomplete evidence")
            for n in page.get("elements", []):
                if n["id"] in ids:
                    raise RuntimeError("AX duplicate element across pages")
                ids.add(n["id"])
                nodes.append(n)
            if not nxt:
                self.last = dict(
                    first, truncated=False, depth_limited=False, next_cursor=None, elements=nodes
                )
                return nodes
            if nxt in seen:
                raise RuntimeError("AX pagination did not progress")
            seen.add(nxt)
            cursor = nxt
        raise RuntimeError("AX pagination incomplete")

    def obsidian_read_node(self, n):
        oid = self.last["observation_id"]
        start = 0
        parts = []
        for _ in range(100):
            r = self.check(self.c.read_text(oid, n["id"], start=start, length=4000))
            parts.append(r["text"])
            nxt = r.get("next_start")
            if nxt is None:
                return "".join(parts)
            if nxt <= start:
                raise RuntimeError("Non-progressing Obsidian text read")
            start = nxt
        raise RuntimeError("Obsidian editor read incomplete")
