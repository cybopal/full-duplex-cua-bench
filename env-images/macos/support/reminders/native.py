"""Guest read-only evidence. Launched only through bounded common ScriptRunner.
Checks: complete source/identity/recurrence/UI -> scoring; local scope -> preservation.
"""

import sys
import threading
import time
import sqlite3
from contextlib import ExitStack
from pathlib import Path
from common.core import ActionError, read_json, dumps, exception_diag
from reminders.diagnostics import attach
from reminders.diagnostics import require
from common.executor import GUEST_PYTHON
from common.ax_worker import NativeAX, UNREADABLE, read_attributes, attribute_matches
from reminders.collect_new import native_uuid

DB_ROOT = Path.home() / "Library/Group Containers/group.com.apple.reminders/Container_v1/Stores"


def guest():
    require(
        Path.home() == Path("/Users/admin")
        and Path(sys.executable).resolve() == Path(GUEST_PYTHON).resolve(),
        "guest",
        "guest Python",
        code="WRONG_ENVIRONMENT",
    )


def store_module():
    """Select the matching store projection for the setup recipe."""
    import os

    version = os.environ["DUPLEXCUA_REMINDER_STORE"]
    if version == "sqlite":
        from reminders import store_sqlite as store
    elif version == "eventkit":
        from reminders import store_eventkit as store
    else:
        raise ValueError("unsupported store projection")
    return store


def event_store():
    import EventKit as E

    status = int(E.EKEventStore.authorizationStatusForEntityType_(E.EKEntityTypeReminder))
    require(
        status == int(E.EKAuthorizationStatusAuthorized),
        "eventkit.authorization",
        "already authorized; no request API",
        status,
        code="SCOPE_VIOLATION",
    )
    return E, E.EKEventStore.alloc().init()


def fetch(store, calendars=None):
    done = threading.Event()
    result = []

    def receive(rows):
        result.append(None if rows is None else list(rows))
        done.set()

    store.fetchRemindersMatchingPredicate_completion_(
        store.predicateForRemindersInCalendars_(calendars), receive
    )
    require(
        done.wait(8) and result and result[0] is not None,
        "eventkit.fetch",
        "complete fetch within 8 seconds",
        code="INVALID_OUTPUT",
    )
    return result[0]


def ek_snapshot():
    E, store = event_store()
    calendars = list(store.calendarsForEntityType_(E.EKEntityTypeReminder))
    items = []
    for r in fetch(store):
        ids = [str(r.calendarItemIdentifier())]
        external = r.calendarItemExternalIdentifier()
        if external:
            ids.append(str(external))
        uuids = []
        for value in ids:
            try:
                u = native_uuid(value)
            except Exception:
                continue
            if u not in uuids:
                uuids.append(u)
        require(bool(uuids), "eventkit.id", "native UUID", code="INVALID_OUTPUT")
        rules = list(r.recurrenceRules() or [])
        alarms = list(r.alarms() or [])
        alarm_evidence = []
        for alarm in alarms:
            absolute = alarm.absoluteDate()
            location = alarm.structuredLocation()
            alarm_evidence.append(
                dict(
                    absolute=None if absolute is None else float(absolute.timeIntervalSince1970()),
                    relative=float(alarm.relativeOffset()),
                    proximity=int(alarm.proximity()),
                    location_present=location is not None,
                )
            )
        url = r.URL()
        items.append(
            dict(
                uuids=uuids,
                calendar_uuid=native_uuid(r.calendar().calendarIdentifier()),
                has_recurrence=bool(r.hasRecurrenceRules()),
                rule_count=len(rules),
                has_alarms=bool(r.hasAlarms()),
                alarms=alarm_evidence,
                url=None if url is None else str(url.absoluteString()),
            )
        )
    return dict(
        complete=True,
        items=items,
        calendars=[
            dict(
                uuid=native_uuid(c.calendarIdentifier()),
                local=int(c.source().sourceType()) == int(E.EKSourceTypeLocal),
                writable=bool(c.allowsContentModifications()),
            )
            for c in calendars
        ],
    )


def window_nodes(windows, attr):
    """Walk only window trees, with native AX equality for shared/cyclic nodes."""
    nodes = []
    seen = []

    def walk(el, parent=None):
        if any(el == previous for previous in seen):
            return
        seen.append(el)
        idx = len(nodes)
        node = dict(id=idx, parent_id=parent)

        class Reader:
            def attr(self, element, key):
                return attr(element, key)

        fields = {
            "AXRole": "role",
            "AXSubrole": "subrole",
            "AXDescription": "description",
            "AXTitle": "title",
            "AXValue": "value",
            "AXSelected": "selected",
            "AXFocused": "focused",
        }
        values = read_attributes(Reader(), el, fields)["values"]
        require(
            isinstance(values.get("AXRole"), str) and bool(values["AXRole"]),
            "ax.role",
            "readable nonempty AXRole",
            code="AX_READ_FAILED",
        )
        for key, v in values.items():
            if isinstance(v, (str, bool, int, float)) or v is None:
                node[fields[key]] = v
        nodes.append(node)
        try:
            children = attr(el, "AXChildren") or []
        except ActionError as exc:
            chain = role_chain(nodes, idx)
            exc.detail.setdefault("diag", {})["role_path"] = [
                {k: n[k] for k in ("role", "subrole", "title") if isinstance(n.get(k), str)} for n in chain
            ][-32:]
            attach(exc)
            if not group_label_children_error(exc, chain):
                raise
            node["children_warning"] = exc.detail["diag"]
            children = []
        for child in children:
            walk(child, idx)

    for window in windows:
        walk(window)
    return nodes


def subtree(nodes, root):
    ids = {root}
    # Nodes from live walker and recorded probes are in preorder.
    for n in nodes:
        if n.get("parent_id") in ids:
            ids.add(n["id"])
    return [n for n in nodes if n["id"] in ids]


class RecordedAX:
    # Omitted descriptor = UNREADABLE; successful None stays None in the JSON tree.
    def attr(self, node, name):
        return node.get(
            {
                "AXRole": "role",
                "AXDescription": "description",
                "AXValue": "value",
                "AXSelected": "selected",
                "AXFocused": "focused",
            }[name],
            UNREADABLE,
        )


def matches(node, name, expected):
    return attribute_matches(RecordedAX(), node, name, expected)


def sidebar_state(nodes, frontmost, unreadable=()):
    try:
        return _sidebar_state(nodes, frontmost, unreadable)
    except ActionError as exc:
        exc.detail.setdefault("diag", {})["unreadable"] = list(unreadable)
        raise attach(exc)


def editor_dialogs(nodes, frontmost):
    """Scoring: apply the benchmark predicate only to a foreground observation.

    AXModal=False does not exclude a pending editor. Background AXWindows are
    not this observation (ax_driver/guest/ax1_native.py:115-130).
    """
    require(
        frontmost == "com.apple.reminders",
        "ax.frontmost",
        "com.apple.reminders",
        frontmost,
        code="AX_STATE_UNSTABLE",
    )
    dialogs = []
    for node in nodes:
        role = node.get("role")
        require(isinstance(role, str) and bool(role), "ax.role", "known AXRole", code="AX_READ_FAILED")
        if role in ("AXSheet", "AXPopover", "AXDialog"):
            dialogs.append(node)
        else:
            # Scoring: an unreadable subrole cannot prove editor absence.
            require("subrole" in node, "ax.dialog.subrole", "readable AXSubrole", code="AX_READ_FAILED")
            if node["subrole"] == "AXDialog":
                dialogs.append(node)
    return dialogs


def observation_window(root, attr):

    # no-value alone allows fallback; read errors propagate unchanged.
    window = attr(root, "AXFocusedWindow")
    source = "AXFocusedWindow"
    if window is None:
        window = attr(root, "AXMainWindow")
        source = "AXMainWindow fallback"
    require(window is not None, "ax.windows", "focused or main window", code="AX_MISSING")
    return window, source


def _sidebar_state(nodes, frontmost, unreadable):
    dialogs = editor_dialogs(nodes, frontmost)
    roots = [
        n for n in nodes if matches(n, "AXRole", "AXOutline") and matches(n, "AXDescription", "Account Lists")
    ]
    if not roots and dialogs:
        raise ActionError("VERIFY_MISMATCH", "ui.dialogs", [], dialogs)
    require(len(roots) == 1, "ax.sidebar", "unique Account Lists", code="AX_MISSING")
    sub = subtree(nodes, roots[0]["id"])
    headers = [n["description"] for n in sub if n.get("role") == "AXRow" and n.get("description")]
    require(bool(headers), "ax.local", "readable local group", code="AX_MISSING")
    require(
        headers in (["My Lists"], ["On My Mac"]), "ax.local", "single local group", code="SCOPE_VIOLATION"
    )
    names = [n["value"] for n in sub if n.get("role") == "AXTextField" and n.get("value")]
    require(
        bool(names) and len(names) == len(set(names)),
        "ax.names",
        "nonempty unique sidebar names",
        code="AX_MISSING",
    )
    selected = []
    for n in sub:
        if (
            n.get("role") == "AXRow"
            and n.get("parent_id") == roots[0]["id"]
            and matches(n, "AXSelected", True)
        ):
            selected += [
                x["value"] for x in subtree(sub, n["id"]) if x.get("role") == "AXTextField" and x.get("value")
            ]
    return dict(
        visible_names=names,
        selected_lists=selected,
        frontmost=frontmost,
        windows=[
            {k: n[k] for k in ("id", "role", "title") if k in n}
            for n in nodes
            if matches(n, "AXRole", "AXWindow")
        ],
        dialogs=dialogs,
        focused_values=[n["value"] for n in nodes if "value" in n and matches(n, "AXFocused", True)],
        nodes=nodes,
        unreadable=list(unreadable),
    )


def role_chain(nodes, idx):
    chain = []
    while idx is not None:
        node = nodes[idx]
        chain.append(node)
        idx = node.get("parent_id")
    return list(reversed(chain))


def group_label_children_error(exc, chain):
    # only this observed My Lists AXChildren leaf failure.
    # No descriptive-attribute exceptions; those all use the public policy.
    diag = exc.detail.get("diag", {})
    if (
        exc.detail["code"] != "AX_READ_FAILED"
        or diag.get("attribute") != "AXChildren"
        or diag.get("returncode") != -25200
    ):
        return False
    roles = [
        "AXWindow",
        "AXSplitGroup",
        "AXLayoutArea",
        "AXScrollArea",
        "AXOutline",
        "AXRow",
        "AXCell",
        "AXRow",
        "AXUnknown",
    ]
    return (
        len(chain) == len(roles)
        and [n.get("role") for n in chain] == roles
        and chain[0].get("title") == "Reminders"
        and chain[0].get("subrole") == "AXStandardWindow"
        and chain[2].get("description") == "Reminder lists"
        and chain[4].get("description") == "Account Lists"
        and chain[5].get("subrole") == "AXOutlineRow"
        and chain[6].get("description") == chain[7].get("description") == "My Lists"
        and chain[8].get("value") == "My Lists"
        and all(chain[8].get(k) in (None, "") for k in ("title", "description", "subrole"))
    )


def ax_attribute(A, el, key, optional=False, *, unreadable=None, required=False):
    # Public policy and diagnostics; no local return-code mapping.
    reader = NativeAX.__new__(NativeAX)
    reader.A = A
    reader.unreadable = [] if unreadable is None else unreadable
    return reader.attr(el, key, optional, required=required)


def ax_snapshot():
    import ApplicationServices as A
    from AppKit import NSRunningApplication, NSWorkspace

    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.apple.reminders")
    require(len(apps) == 1, "ax.app", "one running Reminders", code="AX_MISSING")
    root = A.AXUIElementCreateApplication(apps[0].processIdentifier())
    unreadable = []

    def attr(el, key, optional=False):
        return ax_attribute(A, el, key, optional, unreadable=unreadable)

    try:

        def foreground():
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            require(
                app is not None and app.processIdentifier() == apps[0].processIdentifier(),
                "ax.frontmost",
                "Reminders PID",
                code="AX_STATE_UNSTABLE",
            )
            return str(app.bundleIdentifier())

        frontmost = foreground()
        window, source = observation_window(root, attr)
        nodes = window_nodes([window], attr)
        foreground()
        current, _ = observation_window(root, attr)
        require(current == window, "ax.window.stable", "same focused/main window", code="AX_STATE_UNSTABLE")
        result = sidebar_state(nodes, frontmost, unreadable)
        result["window_source"] = source
        return result
    except ActionError as exc:
        exc.detail.setdefault("diag", {})["unreadable"] = list(unreadable)
        raise attach(exc)


def settle_ui(p, snapshot=None, escape=None):
    """One explicit Escape after show, then a fresh AX read; no retries."""
    snapshot = snapshot or ax_snapshot
    before = snapshot()
    require(
        before["frontmost"] == "com.apple.reminders",
        "ui.dismiss.scope",
        "frontmost Reminders",
        code="VERIFY_MISMATCH",
    )
    if before["selected_lists"] != [p["list"]]:
        raise ActionError(
            "AX_MISSING" if not before["selected_lists"] else "VERIFY_MISMATCH",
            "ui.dismiss.scope",
            [p["list"]],
            before["selected_lists"],
            diag={"unreadable": before.get("unreadable", [])},
        )
    dialogs = before["dialogs"]
    if dialogs:
        require(
            len(dialogs) == 1 and dialogs[0].get("role") == "AXPopover" and dialogs[0].get("focused") is True,
            "ui.dismiss.dialog",
            "one focused AXPopover",
            dialogs,
            code="VERIFY_MISMATCH",
        )
        (escape or escape_reminders)()
        after = snapshot()
    else:
        after = before
    require(after["dialogs"] == [], "ui.dismiss.readback", [], after["dialogs"], code="VERIFY_MISMATCH")
    return dict(escape_sent=bool(dialogs), before=before, after=after)


def escape_reminders():
    # Preservation: PID-targeted event and fresh foreground identity, never global typing.
    from AppKit import NSRunningApplication, NSWorkspace
    import Quartz as Q

    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.apple.reminders")
    require(len(apps) == 1, "ui.dismiss.app", "one Reminders process", code="AX_MISSING")
    pid = apps[0].processIdentifier()
    require(
        NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier() == pid,
        "ui.dismiss.frontmost",
        "Reminders PID",
        code="VERIFY_MISMATCH",
    )
    for down in (True, False):
        Q.CGEventPostToPid(pid, Q.CGEventCreateKeyboardEvent(None, 53, down))
    time.sleep(0.3)  # One event-delivery boundary, never a retry or a success assumption.


def transaction_snapshot(paths, store):
    """Setup evidence: read committed WAL pages in pinned read-only transactions.

    This is a per-store read boundary, not a claim that remindd flushed a JXA
    write. Cross-channel equality rejects stale evidence; no polling or retry.
    Open all read transactions before traversing tables and never checkpoint.
    """
    paths = sorted(map(Path, paths))
    tables = {}
    require(bool(paths), "db.paths", "application stores", code="INVALID_OUTPUT")
    with ExitStack() as stack:
        connections = []
        for path in paths:
            con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            stack.callback(con.close)
            con.execute("PRAGMA query_only=ON")
            con.execute("BEGIN")
            names = [
                r[0]
                for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            ]
            connections.append((path, con, names))
        for path, con, names in connections:
            require(
                con.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                "db.integrity",
                "valid SQLite",
                code="INVALID_OUTPUT",
            )
            tables[str(path)] = {}
            for name in names:
                cursor = con.execute("SELECT * FROM " + store.quoted(name))
                cols = [d[0] for d in cursor.description]
                tables[str(path)][name] = [dict(zip(cols, map(store.atom, row))) for row in cursor.fetchall()]
    return dict(tables=tables, consistent=True, boundary="per-store-read-transaction")


def evidence(work):
    guest()
    store = store_module()
    ui = ax_snapshot()
    ek = ek_snapshot()
    db = transaction_snapshot(DB_ROOT.glob("Data-*.sqlite"), store)
    local = store.reminder_local_sources(db, ui["visible_names"])
    return dict(db=db, local=[dict(source=k[0], pk=k[1], proof=v) for k, v in local.items()], ek=ek, ui=ui)


def safe_error(exc):
    if isinstance(exc, ActionError):
        return attach(exc).detail
    if isinstance(exc, (OSError, sqlite3.Error)):
        return dict(
            code="IO_ERROR",
            step="native.read",
            expected="readable local evidence",
            actual="unavailable",
            message="See diag for diagnostics",
            diag=exception_diag(exc),
        )
    return dict(
        code="INVALID_OUTPUT",
        step="native.evidence",
        expected="supported consistent evidence",
        actual="unavailable",
        message="See diag for diagnostics",
        diag=exception_diag(exc),
    )


def main():
    try:
        p = read_json(sys.argv[1])
        guest()
        result = (
            settle_ui(p)
            if p["op"] == "settle_ui"
            else ax_snapshot()
            if p["op"] == "ui"
            else evidence(Path(sys.argv[1]).parent)
        )
    except Exception as exc:
        # Application-local transport envelope preserves codes absent from the
        # common ScriptRunner allowlist. Adapter.call turns it into failure.
        result = dict(evidence_error=safe_error(exc))
    print(dumps(dict(ok=True, result=result)))


if __name__ == "__main__":
    main()
