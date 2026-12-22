"""Guest subprocess, timed by ScriptRunner. Direct AX: no System Events automation permission."""

import sys
from common.core import ActionError, dumps, read_json, require, exception_diag, sanitize_diag


DESCRIPTIVE_ATTRIBUTES = frozenset(
    (
        "AXSubrole",
        "AXTitle",
        "AXDescription",
        "AXValue",
        "AXIdentifier",
        "AXHelp",
        "AXSelected",
        "AXFocused",
        "AXEnabled",
    )
)
NO_VALUE_CODES = frozenset((-25205, -25212))
UNREADABLE_CODES = frozenset((-25200, -25204))
MODAL_ROLES = frozenset(("AXSheet", "AXDialog", "AXPopover", "AXSystemDialog"))


class _Unreadable:
    def __bool__(self):
        raise TypeError("AX unreadable is not a boolean; use attribute_matches")


UNREADABLE = _Unreadable()


def read_attribute(copy_attribute, node, name, *, unreadable, role_path=None, required=False):
    """adapter: copy_attribute(node, name) returns (rc, value).

    NoValue/AttributeUnsupported are absent values, including required reads.
    Only descriptive Failure/CannotComplete may return UNREADABLE; required
    overrides that tolerance. InvalidUIElement aborts for scheduler-level rerun.
    The caller owns a fresh unreadable list per readback/action.
    """
    rc, value = copy_attribute(node, name)
    if rc == 0:
        return value
    if rc in NO_VALUE_CODES:
        return [] if name == "AXChildren" else None
    try:
        path = role_path(node, name) if role_path else []
    except Exception:
        path = []
    diag = sanitize_diag(dict(attribute=name, returncode=int(rc), role_path=path))
    if not required and name in DESCRIPTIVE_ATTRIBUTES and rc in UNREADABLE_CODES:
        if diag not in unreadable:
            unreadable.append(diag)
        return UNREADABLE
    code = "AX_STATE_UNSTABLE" if rc == -25202 else "AX_READ_FAILED"
    raise ActionError(code, "ax.attribute", 0, int(rc), diag=diag)


def read_attributes(ax, node, names):
    """JSON-safe values + unreadable; unreadable keys are absent, never null/empty."""
    values = {}
    for name in names:
        value = ax.attr(node, name)
        if value is not UNREADABLE:
            values[name] = value
    return dict(values=values, unreadable=list(getattr(ax, "unreadable", [])))


def attribute_matches(ax, node, name, expected):
    value = ax.attr(node, name)
    return value is not UNREADABLE and isinstance(value, type(expected)) and value == expected


def one(items, step, ax=None):
    if len(items) != 1:
        raise ActionError(
            "AX_MISSING" if not items else "AMBIGUOUS",
            step,
            1,
            len(items),
            diag={"unreadable": list(getattr(ax, "unreadable", []))} if ax else None,
        )
    return items[0]


def click_menu(ax, path):
    bar = ax.attr(ax.root, "AXMenuBar")
    children = ax.attr(bar, "AXChildren")
    for index, name in enumerate(path):
        item = one([c for c in children if attribute_matches(ax, c, "AXTitle", name)], "menu.locate", ax)
        if index == len(path) - 1:
            enabled = ax.attr(item, "AXEnabled")
            if enabled is UNREADABLE:
                one([], "menu.enabled", ax)
            require(bool(enabled), "menu.enabled", True, False, code="AX_DISABLED")
            ax.press(item)
            return {"pressed": True, "unreadable": list(getattr(ax, "unreadable", []))}
        menu = one(
            [c for c in ax.attr(item, "AXChildren") if attribute_matches(ax, c, "AXRole", "AXMenu")],
            "menu.submenu",
            ax,
        )
        children = ax.attr(menu, "AXChildren")


def walk(ax, node):
    yield node
    for child in ax.attr(node, "AXChildren") or []:
        yield from walk(ax, child)


def click_dialog(ax, marker, button):
    windows = ax.attr(ax.root, "AXWindows")
    sheets, candidates = [], []
    for window in windows:
        rows = list(walk(ax, window))
        sheets.extend(n for n in rows if ax.attr(n, "AXRole") == "AXSheet")
        candidates.append(window)

    def matches(root):
        return any(
            attribute_matches(ax, n, field, marker)
            for n in walk(ax, root)
            for field in ("AXTitle", "AXValue", "AXDescription")
        )

    hits = [s for s in sheets if matches(s)]
    root = one(hits or [w for w in candidates if matches(w)], "dialog.locate", ax)
    target = one(
        [
            n
            for n in walk(ax, root)
            if ax.attr(n, "AXRole") == "AXButton" and attribute_matches(ax, n, "AXTitle", button)
        ],
        "dialog.button",
        ax,
    )
    enabled = ax.attr(target, "AXEnabled")
    if enabled is UNREADABLE:
        one([], "dialog.enabled", ax)
    require(bool(enabled), "dialog.enabled", True, False, code="AX_DISABLED")
    ax.press(target)
    return {"pressed": True, "unreadable": list(getattr(ax, "unreadable", []))}


def assert_no_dialogs(ax):
    """Prove absence by reading every window descendant; unknown roles fail closed."""
    for window in ax.attr(ax.root, "AXWindows"):
        for node in walk(ax, window):
            role = ax.attr(node, "AXRole")
            if not isinstance(role, str) or not role:
                raise ActionError(
                    "AX_READ_FAILED",
                    "ax.attribute",
                    diag={"attribute": "AXRole", "unreadable": list(getattr(ax, "unreadable", []))},
                )
            attrs = read_attributes(ax, node, sorted(DESCRIPTIVE_ATTRIBUTES))
            if role in MODAL_ROLES or attrs["values"].get("AXSubrole") in MODAL_ROLES:
                raise ActionError(
                    "AX_FAILED", "dialog.absence", False, True, diag={"unreadable": attrs["unreadable"]}
                )
    return {"present": False, "unreadable": list(getattr(ax, "unreadable", []))}


class NativeAX:
    def __init__(self, bundle):
        import ApplicationServices as A
        from AppKit import NSRunningApplication, NSWorkspace

        self.A = A
        self.unreadable = []
        app = one(
            list(NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle)), "ax.application"
        )
        # Caller establishes final selection/activation explicitly; never click a background app's menu.
        require(
            NSWorkspace.sharedWorkspace().frontmostApplication().processIdentifier()
            == app.processIdentifier(),
            "ax.frontmost",
            "target app frontmost",
            code="AX_FAILED",
        )
        self.root = A.AXUIElementCreateApplication(app.processIdentifier())

    def attr(self, node, name, optional=False, *, required=False):
        # optional is retained for callers; it can never relax structural reads.
        if not hasattr(self, "unreadable"):
            self.unreadable = []
        return read_attribute(
            lambda n, a: self.A.AXUIElementCopyAttributeValue(n, a, None),
            node,
            name,
            unreadable=self.unreadable,
            role_path=self.role_path,
            required=required,
        )

    def role_path(self, node, failed_attribute=None):
        # Scoring correctness: best-effort diagnostics cannot replace the original error.
        # Use raw reads to avoid recursively diagnosing a diagnostic read failure.
        def read(element, name):
            try:
                rc, value = self.A.AXUIElementCopyAttributeValue(element, name, None)
                return value if rc == 0 else None
            except Exception:
                return None

        path, seen = [], []
        while node is not None and len(seen) < 32:
            if any(node == previous for previous in seen):
                break
            seen.append(node)
            part = {}
            for key, name in (("role", "AXRole"), ("subrole", "AXSubrole"), ("title", "AXTitle")):
                value = None if len(seen) == 1 and name == failed_attribute else read(node, name)
                if isinstance(value, str):
                    part[key] = value
            path.append(part)
            node = read(node, "AXParent")
        return list(reversed(path))

    def press(self, node):
        rc = self.A.AXUIElementPerformAction(node, "AXPress")
        require(rc == 0, "ax.press", 0, int(rc), code="AX_FAILED")


def execute(data, factory=NativeAX):
    op = data.get("op")
    require(op in ("menu", "dialog", "no_dialogs"), "ax.op", "menu, dialog or no_dialogs")
    if op == "dialog":
        # This worker cannot acknowledge authorization dialogs, even when called directly.
        require(
            (data.get("bundle_id"), data.get("marker"), data.get("button"))
            in (
                ("com.apple.Notes", "Welcome to Notes", "Continue"),
                ("com.apple.Notes", "Turn On iCloud", "Cancel"),
            ),
            "dialog.scope",
            "known Notes startup dialog",
            code="SCOPE_VIOLATION",
        )
    elif op == "menu":
        require(
            isinstance(data.get("path"), list)
            and len(data["path"]) >= 2
            and all(isinstance(p, str) and p for p in data["path"]),
            "menu.path",
            "exact menu path",
        )
    ax = factory(data["bundle_id"])
    if op == "no_dialogs":
        return assert_no_dialogs(ax)
    return click_menu(ax, data["path"]) if op == "menu" else click_dialog(ax, data["marker"], data["button"])


def main(argv):
    try:
        require(len(argv) == 1, "arguments", "one JSON path")
        result = execute(read_json(argv[0]))
        print(dumps({"ok": True, "result": result}))
    except ActionError as exc:
        error = dict(exc.detail)
        row = {"ok": False, "error": error}
        if "diag" in error:
            row["diag"] = error.pop("diag")
        print(dumps(row))
    except Exception as exc:
        print(dumps({"ok": False, "error": {"code": "SCRIPT_FAILED"}, "diag": exception_diag(exc)}))
    # Internal worker uses a JSON success/failure envelope; public entry converts failure to exit 1.


if __name__ == "__main__":
    main(sys.argv[1:])
