"""One Music preflight, on the main thread of a disposable guest interpreter."""

import json
import signal
import sys
import time


def check_deadline(deadline):
    if time.monotonic() >= deadline:
        raise TimeoutError("Music AX preflight budget exhausted")


def dismiss_menu(client, app, deadline):
    backend = client.svc.backend
    if (app or {}).get("bundle_id") != "com.apple.Music" or backend.frontmost() != app:
        raise RuntimeError("Music foreground changed before menu dismissal")
    check_deadline(deadline)
    send_key = backend.key

    def guarded_key(key, modifiers=()):
        # The service runs its policy guard and can retry /bin/ps before it
        # reaches the backend. Those waits must remain cancellable.
        if backend.frontmost() != app:
            raise RuntimeError("Music foreground changed before menu dismissal")
        cancelled = False

        def cancel(signum, frame):
            nonlocal cancelled
            cancelled = True

        # Defer termination only across the native down/up pair.
        previous = signal.signal(signal.SIGTERM, cancel)
        try:
            check_deadline(deadline)
            if not cancelled:
                return send_key(key, modifiers)
        finally:
            signal.signal(signal.SIGTERM, previous)
            if cancelled:
                # Bypass service error handling, retries and success output.
                raise SystemExit(128 + signal.SIGTERM)

    # This backend belongs exclusively to this single preflight.
    backend.key = guarded_key
    try:
        result = client.press_key("escape")
    finally:
        backend.key = send_key
    check_deadline(deadline)
    if not result.get("ok"):
        raise RuntimeError("Music active menu Escape failed: " + repr(result.get("error")))


def prepare_ui(client, diag, *, deadline):
    """Dismiss only an exposed menu. Reacquire the tree after every Escape."""

    def visible(n):
        b = n.get("bounds") or {}
        v = n.get("visibility") or {}
        return (
            b.get("width", 0) > 0
            and b.get("height", 0) > 0
            and v.get("ax_hidden") is not True
            and v.get("main_display_intersection") not in ("outside", "empty")
        )

    diag["ui_action"] = "none"
    for escapes in range(4):
        check_deadline(deadline)
        obs, ns = client.observe_all(
            expected_bundle_id="com.apple.Music", max_depth=50, max_pages=30, collecting=True
        )
        check_deadline(deadline)
        if obs.get("truncated") or obs.get("depth_limited"):
            raise RuntimeError("Music preflight AX tree incomplete")
        by_id = {n["id"]: n for n in ns}
        dialogs = [
            n
            for n in ns
            if n["role"] in ("AXSheet", "AXDialog", "AXAlert", "AXPopover")
            or n.get("subrole") in ("AXDialog", "AXSystemDialog", "AXAlert")
            or n.get("modal") is True
        ]
        menus = []
        for n in ns:
            if n["role"] != "AXMenu" or not visible(n):
                continue
            parent = by_id.get(n.get("parent_id"), {})
            if parent.get("role") == "AXMenuBarItem":
                if by_id.get(parent.get("parent_id"), {}).get("role") != "AXMenuBar":
                    continue
            menus.append(n)
        if not escapes:
            diag["ui_before"] = {
                "window_source": obs.get("window_source"),
                "window": next((n.get("title") for n in ns if n["role"] == "AXWindow"), None),
                "dialogs": len(dialogs),
                "visible_menus": len(menus),
            }
        if dialogs or not menus:
            return
        if escapes == 3:
            raise RuntimeError("Music active menu remained after three Escapes")
        dismiss_menu(client, obs.get("app"), deadline)
        diag["ui_action"] = (
            "dismissed_one_active_menu_with_escape" if not escapes else "dismissed_menu_stack_with_escape"
        )
        diag["escape_count"] = escapes + 1


def main(deadline):
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    from .ax_client import ProbeClient
    import tempfile

    check_deadline(deadline)
    diag = {}
    try:
        with tempfile.TemporaryDirectory() as audit:
            client = ProbeClient(audit + "/ax.jsonl")
            prepare_ui(client, diag, deadline=deadline)
    except RuntimeError as exc:
        # Flattening a chain could turn a mixed failure into a pure AX error.
        if exc.__cause__ is not None or exc.__context__ is not None:
            raise
        print(json.dumps({"diagnostics": diag, "error": str(exc)}))
    else:
        print(json.dumps({"diagnostics": diag}))


if __name__ == "__main__":
    main(float(sys.argv[1]))
