"""Notes-only fresh File menu, with selection proof at the point of use.

Checks prevent wrong scoring (closed menus may be stale) and non-target damage
(the foreground main window, selected folder/row and exact editor must agree).
The experimental collector continues to use read_ax.py unchanged.
"""

import sys
from common.ax_worker import NativeAX, one, attribute_matches
from common.core import ActionError, dumps, read_json, require, verify_equal
from notes.read_ax import observe_operation
from notes.model import diagnosed, error_detail
from notes.folder_ui import ensure_sidebar


class PinAX(NativeAX):
    def cancel(self, menu):
        rc = self.A.AXUIElementPerformAction(menu, "AXCancel")
        require(rc == 0, "menu.cancel", 0, int(rc), code="AX_FAILED")


def file_menu(ax):
    bar = ax.attr(ax.root, "AXMenuBar")
    item = one(
        [n for n in ax.attr(bar, "AXChildren") if attribute_matches(ax, n, "AXTitle", "File")],
        "menu.file",
        ax,
    )
    menu = one(
        [n for n in ax.attr(item, "AXChildren") if attribute_matches(ax, n, "AXRole", "AXMenu")],
        "menu.submenu",
        ax,
    )
    return item, menu


def selected(ax, q):
    # Re-read the actual foreground/main window on BOTH sides of opening File.
    verify_equal(True, ax.attr(ax.root, "AXFrontmost"), "pin.frontmost")
    windows = list(ax.attr(ax.root, "AXWindows"))
    window = one(windows, "pin.window", ax)
    verify_equal(True, ax.attr(window, "AXMain"), "pin.main_window")
    require(
        ax.attr(ax.root, "AXFocusedWindow") == window,
        "pin.focused_window",
        "selected Notes main window",
        code="VERIFY_MISMATCH",
    )
    state = observe_operation(dict(q, op="selected"), ax, lambda _: None)
    for key in ("folder", "title", "text"):
        verify_equal(q[key], state[key], "pin." + key)
    verify_equal(["Notes"], state["windows"], "pin.windows")
    verify_equal([], state["dialogs"], "pin.dialogs")
    verify_equal(["folders", "notes", "editor"], state["panels"], "pin.panels")
    return state


@diagnosed
def execute(q, factory=PinAX):
    require(q.get("op") in ("selected", "pin_menu"), "pin.op", "selected or pin_menu")
    ax = factory("com.apple.Notes")
    opened = False
    menu = None
    try:
        # UI preparation only; all original strict folder/row/editor/pin proofs
        # below still run after expansion, including on idempotent reruns.
        ensure_sidebar(ax)
        selected(ax, q)  # Closed menu state is deliberately NOT a pin decision.
        item, menu = file_menu(ax)
        ax.press(item)
        opened = True
        _, menu = file_menu(ax)  # Discard menu references from before expansion.
        state = selected(ax, q)
        if q["op"] == "pin_menu":
            require(type(q.get("pinned")) is bool, "pin.desired", "boolean")
            verify_equal(not q["pinned"], state["pinned"], "menu.before")
            title = "Pin Note" if q["pinned"] else "Unpin Note"
            item = one(
                [n for n in ax.attr(menu, "AXChildren") if attribute_matches(ax, n, "AXTitle", title)],
                "menu.locate",
                ax,
            )
            verify_equal(True, ax.attr(item, "AXEnabled"), "menu.enabled")
            # No navigation between this same-window proof and the sole pin press.
            verify_equal(not q["pinned"], selected(ax, q)["pinned"], "menu.before_press")
            ax.press(item)
            opened = False  # A successful leaf action dismisses its menu.
            return dict(pressed=True, unreadable=list(getattr(ax, "unreadable", [])))
        ax.cancel(menu)
        opened = False
        state["unreadable"] = list(getattr(ax, "unreadable", []))
        return state
    except ActionError as exc:
        diag = exc.detail.setdefault("diag", {})
        diag.update(
            command="AX File opened=" + str(opened) + "; id=" + str(q.get("id")),
            unreadable=list(getattr(ax, "unreadable", [])),
        )
        if opened and menu is not None:
            try:
                ax.cancel(menu)
            except ActionError as cleanup:
                diag["command"] += "; cancel failed: " + cleanup.detail["step"]
        raise


if __name__ == "__main__":
    try:
        print(dumps(dict(ok=True, result=execute(read_json(sys.argv[1])))))
    except Exception as exc:
        print(dumps(dict(ok=False, error=error_detail(exc))))
