"""Guest-only LibreOffice setup and post-audit UI operations."""
import time


def application():
    from AppKit import NSRunningApplication

    running = NSRunningApplication.runningApplicationsWithBundleIdentifier_("org.libreoffice.script")
    if len(running) > 1:
        raise RuntimeError("ambiguous LibreOffice process")
    return running[0] if running else None


def activate():
    from AppKit import NSApplicationActivateIgnoringOtherApps

    app = application()
    if app is None or not app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps):
        raise RuntimeError("cannot activate LibreOffice")
    return app


def dismiss():
    """Cancel blockers only. Never confirm an edit, save a file or close a document."""
    import ApplicationServices as ax
    import Quartz

    app = application()
    if app is None:
        return []
    pid = app.processIdentifier()
    root = ax.AXUIElementCreateApplication(pid)
    ax.AXUIElementSetMessagingTimeout(root, 0.3)

    def attr(node, name, required=False):
        error, value = ax.AXUIElementCopyAttributeValue(node, "AX" + name, None)
        if error and required:
            raise RuntimeError("cannot read LibreOffice " + name)
        return None if error else value

    def blockers():
        for window in attr(root, "Windows", True) or ():
            for sheet in attr(window, "Sheets") or ():
                yield "sheet", sheet
            if attr(window, "Subrole") in ("AXDialog", "AXSystemDialog"):
                yield "dialog", window
        for item in attr(attr(root, "MenuBar", True), "Children", True) or ():
            if attr(item, "Selected"):
                yield "menu", item
        focus = attr(root, "FocusedUIElement")
        if focus is not None and attr(focus, "Role") in ("AXMenu", "AXMenuItem"):
            yield "context_menu", focus
        # Some popups have a window but no focused accessibility element.
        windows = Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID)
        for win in windows or ():
            bounds = win.get("kCGWindowBounds") or {}
            if (win.get("kCGWindowOwnerPID") == pid and win.get("kCGWindowLayer", 0) >= 100
                    and min(bounds.get("Width", 0), bounds.get("Height", 0)) > 20):
                yield "popup", None

    actions = []
    previous = None
    for attempt in range(4):
        pending = next(blockers(), None)
        if pending is None:
            return actions
        if attempt == 3:
            raise RuntimeError("LibreOffice panel still open")
        kind, node = pending
        cancelled = False
        if node is not None and previous != kind:
            button = attr(node, "CancelButton")
            if button is not None:
                cancelled = ax.AXUIElementPerformAction(button, "AXPress") == 0
            if not cancelled:
                cancelled = ax.AXUIElementPerformAction(node, "AXCancel") == 0
        if not cancelled:
            if not app.isActive():
                raise RuntimeError("LibreOffice lost focus before cancellation")
            for down in (True, False):
                Quartz.CGEventPost(Quartz.kCGSessionEventTap, Quartz.CGEventCreateKeyboardEvent(None, 53, down))
        actions.append(dict(kind=kind, method="cancel" if cancelled else "escape"))
        previous = kind
        time.sleep(0.15)
