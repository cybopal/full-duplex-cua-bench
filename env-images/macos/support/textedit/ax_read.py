"""Guest-only read-only AX evidence, with common attribute semantics."""

import sys
from pathlib import Path
from common.core import ActionError, dumps, read_json, require
from common.ax_worker import NativeAX, UNREADABLE, MODAL_ROLES
from textedit.diagnostics import failure


class ReadOnlyAX(NativeAX):
    """Reuse common attr/role_path without requiring or changing foreground state."""

    def __init__(self, api, root):
        self.A = api
        self.root = root
        self.unreadable = []


def read(terminal=False):
    import ApplicationServices as A
    from AppKit import NSRunningApplication, NSWorkspace
    from urllib.parse import unquote, urlsplit

    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_("com.apple.TextEdit")
    if not apps and terminal:
        return {
            "frontmost": False,
            "front_path": None,
            "windows": [],
            "dialogs": [],
            "terminal_unavailable": "application_quit",
            "unreadable": [],
        }
    require(len(apps) == 1, "ax.application", "one TextEdit process", len(apps), code="AX_MISSING")
    ax = ReadOnlyAX(A, A.AXUIElementCreateApplication(apps[0].processIdentifier()))

    def path(e):
        # AXDocument is identity evidence, not an optional descriptive attribute.
        url = ax.attr(e, "AXDocument")
        return unquote(urlsplit(str(url)).path) if url else None

    windows = list(ax.attr(ax.root, "AXWindows"))
    dialogs = []

    def walk(e, depth=0):
        require(depth <= 80, "ax.tree", "complete bounded tree", code="AX_READ_FAILED")
        role = ax.attr(e, "AXRole")
        sub = ax.attr(e, "AXSubrole")
        require(isinstance(role, str) and bool(role), "ax.role", "known role", code="AX_READ_FAILED")
        if role in MODAL_ROLES or (sub is not UNREADABLE and sub in MODAL_ROLES):
            item = {"role": str(role)}
            title = ax.attr(e, "AXTitle")
            if title is not UNREADABLE:
                item["title"] = str(title or "")
            dialogs.append(item)
        # Common maps NoValue/AttributeUnsupported children to [];
        # actual structural read failures still abort, including on leaf buttons.
        for child in ax.attr(e, "AXChildren") or []:
            walk(child, depth + 1)

    focused = ax.attr(ax.root, "AXFocusedWindow")
    for w in windows:
        walk(w)
    if focused is not None and focused not in windows:
        walk(focused)
    front = NSWorkspace.sharedWorkspace().frontmostApplication()
    document_windows = []
    for w in windows:
        title = ax.attr(w, "AXTitle")
        document_path = path(w)
        if title is UNREADABLE:
            # A path proves this is a document window; an unknown title cannot
            # prove that a pathless window is a harmless blank auxiliary window.
            if not document_path:
                raise ActionError("AX_MISSING", "ax.window", diag={"unreadable": ax.unreadable})
            document_windows.append({"path": document_path})
        elif title or document_path:
            document_windows.append({"title": str(title or ""), "path": document_path})
    result = {
        "frontmost": bool(front and front.bundleIdentifier() == "com.apple.TextEdit"),
        "front_path": path(focused) if focused is not None else None,
        "windows": document_windows,
        "dialogs": dialogs,
        "unreadable": list(ax.unreadable),
    }
    if terminal:
        from textedit.actions import read_path

        reason = "uncommitted_dialog" if dialogs else "windows_closed" if not windows else None
        if reason is None:
            for w in document_windows:
                if not w["path"]:
                    reason = "unsaved_document"
                    break
                read_path(w["path"])
                if not Path(w["path"]).is_file():
                    reason = "unsaved_document"
                    break
        result["terminal_unavailable"] = reason
    return result


def main(argv):
    try:
        p = read_json(argv[0])
        print(dumps({"ok": True, "result": read(terminal=p.get("terminal", False))}))
    except Exception as exc:
        print(dumps(failure(exc, "AX_READ_FAILED", "ax.attribute")))


if __name__ == "__main__":
    main(sys.argv[1:])
