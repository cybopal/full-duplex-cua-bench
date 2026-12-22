"""One explicit AX action, bracketed by caller's independent semantic readback.

Worker and readback ActionErrors propagate unchanged, including detail.diag.
"""

from pathlib import Path
from .core import require, verify_equal, dumps

WORKER = Path(__file__).with_name("ax_worker.py")
DIALOGS = {
    "notes_welcome": ("com.apple.Notes", "Welcome to Notes", "Continue"),
    "notes_icloud": ("com.apple.Notes", "Turn On iCloud", "Cancel"),
}


def menu_click(runner, bundle_id, path, readback, expected, *, expected_before, timeout_s=10):
    require(
        isinstance(bundle_id, str) and bundle_id.startswith("com.apple."),
        "menu.bundle",
        "application bundle id",
    )
    require(
        isinstance(path, list) and len(path) >= 2 and all(isinstance(x, str) and x for x in path),
        "menu.path",
        "exact menu path of at least two names",
    )
    before = readback()
    if dumps(before) == dumps(expected):
        return dict(changed=False, snapshot=before, unreadable=[])
    # The full selected object identity and its prior state must match before the click.
    verify_equal(expected_before, before, "menu.before")
    action = runner.call(
        WORKER, dict(op="menu", bundle_id=bundle_id, path=path), language="Python", timeout_s=timeout_s
    )
    after = readback()
    verify_equal(expected, after, "menu.readback")
    return dict(changed=True, snapshot=after, unreadable=action.get("unreadable", []))


def dismiss_dialog(runner, dialog, readback, *, timeout_s=10):
    require(dialog in DIALOGS, "dialog", "named non-permission first-run dialog")
    expected = {"dialog": dialog, "present": False}
    before = readback()
    if dumps(before) == dumps(expected):
        return dict(changed=False, snapshot=before, unreadable=[])
    verify_equal({"dialog": dialog, "present": True}, before, "dialog.before")
    bundle, marker, button = DIALOGS[dialog]
    action = runner.call(
        WORKER,
        dict(op="dialog", bundle_id=bundle, marker=marker, button=button),
        language="Python",
        timeout_s=timeout_s,
    )
    after = readback()
    verify_equal(expected, after, "dialog.readback")
    return dict(changed=True, snapshot=after, unreadable=action.get("unreadable", []))


def no_dialogs(runner, bundle_id, *, timeout_s=10):
    """Timed guest readback, returning present=False only after complete AX proof."""
    return runner.call(
        WORKER, dict(op="no_dialogs", bundle_id=bundle_id), language="Python", timeout_s=timeout_s
    )
