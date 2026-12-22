"""Setup-only Notes UI operations; original collector stays read-only/unmodified.

Checks prevent wrong scoring (complete tree, exact completion) and non-target
writes (frontmost main window, unique enabled controls, one mutation).
"""

import sys
import time
from common.ax_worker import NativeAX, one, walk, attribute_matches, MODAL_ROLES, read_attributes
from common.core import dumps, read_json, require, verify_equal
from notes.read_ax import no_dialogs_in_sample
from notes.model import diagnosed, error_detail


def windows_and_rows(ax):
    windows = list(ax.attr(ax.root, "AXWindows"))
    rows = [(w, list(walk(ax, w))) for w in windows]
    for _, nodes in rows:
        for n in nodes:
            role = ax.attr(n, "AXRole")
            require(
                isinstance(role, str) and bool(role), "folder.role", "readable role", code="AX_READ_FAILED"
            )
    return windows, rows


def main_sample(ax):
    verify_equal(True, ax.attr(ax.root, "AXFrontmost"), "folder.frontmost")
    windows, trees = windows_and_rows(ax)
    no_dialogs_in_sample(ax, windows)
    w, rows = one(trees, "folder.window", ax)
    verify_equal(True, ax.attr(w, "AXMain"), "folder.main_window")
    verify_equal(True, ax.attr(ax.root, "AXFocusedWindow") == w, "folder.focused_window")
    one([w] if attribute_matches(ax, w, "AXTitle", "Notes") else [], "folder.window_title", ax)
    one(
        [
            n
            for n in rows
            if attribute_matches(ax, n, "AXRole", "AXTable")
            and attribute_matches(ax, n, "AXDescription", "My Notes")
        ],
        "folder.main_table",
        ax,
    )
    return w, rows


def enabled_press(ax, n, step):
    one([n] if attribute_matches(ax, n, "AXEnabled", True) else [], step + ".enabled", ax)
    ax.press(n)


def bounded_sample(sample, complete, step, pause=time.sleep, clock=time.monotonic):
    # Only successfully read, incomplete semantic states are observed again.
    # Worker itself also has the caller's hard subprocess timeout (normally 10s).
    deadline = clock() + 3.0
    for attempt in range(16):
        result = sample()
        require(clock() <= deadline, step, "completion within 3 seconds", code="TIMEOUT")
        if complete(result):
            return result
        if attempt == 15:
            break
        pause(min(0.2, max(0, deadline - clock())))
    require(False, step, "completion within 3 seconds / 16 samples", code="TIMEOUT")


def ensure_sidebar(ax, pause=time.sleep, clock=time.monotonic):
    def sample():
        _, rows = main_sample(ax)
        outlines = [n for n in rows if attribute_matches(ax, n, "AXRole", "AXOutline")]
        require(len(outlines) <= 1, "sidebar.outline", "at most one outline", code="AMBIGUOUS")
        return rows, outlines

    rows, outlines = sample()
    if outlines:
        return False
    toolbar = one([n for n in rows if attribute_matches(ax, n, "AXRole", "AXToolbar")], "sidebar.toolbar", ax)
    button = one(
        [
            n
            for n in walk(ax, toolbar)
            if attribute_matches(ax, n, "AXRole", "AXButton")
            and attribute_matches(ax, n, "AXDescription", "Folders")
        ],
        "sidebar.button",
        ax,
    )
    enabled_press(ax, button, "sidebar.button")
    bounded_sample(sample, lambda value: bool(value[1]), "sidebar.completion", pause, clock)
    return True


class FolderAX(NativeAX):
    def set_value(self, element, value):
        rc = self.A.AXUIElementSetAttributeValue(element, "AXValue", value)
        require(rc == 0, "folder.set_value", 0, int(rc), code="AX_FAILED")


def create_folder(ax, name, pause=time.sleep, clock=time.monotonic):
    main_sample(ax)  # A pre-existing dialog never belongs to this action.
    bar = ax.attr(ax.root, "AXMenuBar")
    file = one(
        [n for n in ax.attr(bar, "AXChildren") if attribute_matches(ax, n, "AXTitle", "File")],
        "folder.file",
        ax,
    )
    ax.press(file)
    menu = one(
        [n for n in ax.attr(file, "AXChildren") if attribute_matches(ax, n, "AXRole", "AXMenu")],
        "folder.menu",
        ax,
    )
    item = one(
        [n for n in ax.attr(menu, "AXChildren") if attribute_matches(ax, n, "AXTitle", "New Folder")],
        "folder.new",
        ax,
    )
    enabled_press(ax, item, "folder.new")

    def dialog_sample():
        verify_equal(True, ax.attr(ax.root, "AXFrontmost"), "folder.frontmost")
        windows, trees = windows_and_rows(ax)
        modals = []
        for _, rows in trees:
            for n in rows:
                sub = read_attributes(ax, n, ("AXSubrole",))["values"].get("AXSubrole")
                if ax.attr(n, "AXRole") in MODAL_ROLES or sub in MODAL_ROLES:
                    modals.append(n)
        require(len(modals) <= 1, "folder.dialog", "one new folder dialog", code="AMBIGUOUS")
        if not modals:
            no_dialogs_in_sample(ax, windows)
            return None
        root = modals[0]
        require(
            ax.attr(root, "AXRole") in ("AXSheet", "AXDialog")
            or attribute_matches(ax, root, "AXSubrole", "AXDialog"),
            "folder.dialog",
            "new folder sheet/dialog",
            code="AX_FAILED",
        )
        nodes = list(walk(ax, root))
        field = one(
            [n for n in nodes if attribute_matches(ax, n, "AXRole", "AXTextField")], "folder.name_field", ax
        )
        buttons = {}
        for title in ("OK", "Cancel"):
            buttons[title] = one(
                [
                    n
                    for n in nodes
                    if attribute_matches(ax, n, "AXRole", "AXButton")
                    and attribute_matches(ax, n, "AXTitle", title)
                ],
                "folder." + title,
                ax,
            )
        return root, field, buttons

    root, field, buttons = bounded_sample(
        dialog_sample, lambda x: x is not None, "folder.dialog_completion", pause, clock
    )
    ax.set_value(field, name)
    verify_equal(name, ax.attr(field, "AXValue"), "folder.name_readback")
    fresh_root, fresh_field, buttons = dialog_sample()
    verify_equal(True, fresh_root == root, "folder.same_dialog")
    verify_equal(name, ax.attr(fresh_field, "AXValue"), "folder.name_before_press")
    enabled_press(ax, buttons["OK"], "folder.OK")

    # A remaining own sheet may be rendering; any other modal/read failure aborts.
    def closed():
        current = dialog_sample()
        if current is None:
            return True
        verify_equal(True, current[0] == root, "folder.same_dialog")
        return False

    bounded_sample(closed, bool, "folder.close_completion", pause, clock)
    ensure_sidebar(ax, pause, clock)
    return {"created": True}


@diagnosed
def execute(q, factory=FolderAX, pause=time.sleep, clock=time.monotonic):
    require(q.get("op") == "create_folder", "folder.op", "create_folder")
    require(isinstance(q.get("name"), str) and bool(q["name"]), "folder.name", "nonempty name")
    ax = factory("com.apple.Notes")
    try:
        result = create_folder(ax, q["name"], pause, clock)
        result["unreadable"] = list(getattr(ax, "unreadable", []))
        return result
    except Exception as exc:
        if hasattr(exc, "detail"):
            exc.detail.setdefault("diag", {})["unreadable"] = list(getattr(ax, "unreadable", []))
        raise


if __name__ == "__main__":
    try:
        print(dumps(dict(ok=True, result=execute(read_json(sys.argv[1])))))
    except Exception as exc:
        print(dumps(dict(ok=False, error=error_detail(exc))))
